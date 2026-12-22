"""PerchLM 硬件自动检测与智能推荐引擎。

严格实现《PerchLM 开发总提示词》第 3 节规范：
- 3.1 采集项：CPU、物理/空闲内存、多显卡（NVIDIA/AMD/核显）与显存、CUDA/ROCm/DirectML、磁盘与类型、Windows 版本
- 3.2 设备优先级：独立显卡优先，多独显由用户选择，核显仅兜底
- 3.3 表 1 全部 6 条硬性阻断与告警规则（优先级高于分级推荐）
- 3.4 表 2 NVIDIA 5 档、AMD ROCm/DirectML、核显 iGPU 3 档分级推荐
- 3.5 结构化推荐卡片输出 + 4.1 双模型并排对比硬件承载校验
全部采集与运算均在本地完成，零网络上报。
"""

from __future__ import annotations

import os
import json
import platform
import re
import shutil
import subprocess
from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional

from .subproc import hidden_kwargs


class GpuVendor(str, Enum):
    NVIDIA = "NVIDIA"
    AMD = "AMD"
    INTEL = "Intel"
    UNKNOWN = "Unknown"


class DiskType(str, Enum):
    NVME = "NVMe"
    SSD = "SSD"
    HDD = "HDD"
    UNKNOWN = "Unknown"


class AlertSeverity(str, Enum):
    BLOCK = "block"          # 硬性阻断（禁止执行）
    CRITICAL = "critical"    # 红色高风险告警（允许强制启动或全局警示）
    WARNING = "warning"      # 黄色警告


@dataclass
class GpuInfo:
    index: int
    name: str
    vendor: GpuVendor
    is_dedicated: bool
    total_vram_gb: float
    free_vram_gb: float
    driver_version: str = ""
    cuda_available: bool = False
    cuda_version: str = ""
    rocm_available: bool = False
    directml_available: bool = False


@dataclass
class DiskInfo:
    mount_point: str
    free_gb: float
    total_gb: float
    disk_type: DiskType = DiskType.UNKNOWN


@dataclass
class HardwareProfile:
    os_name: str
    os_version: str
    cpu_model: str
    cpu_physical_cores: int
    cpu_logical_threads: int
    total_ram_gb: float
    free_ram_gb: float
    gpus: List[GpuInfo] = field(default_factory=list)
    disks: List[DiskInfo] = field(default_factory=list)
    selected_gpu_index: Optional[int] = None

    def get_primary_gpu(self) -> Optional[GpuInfo]:
        """3.2 设备选择优先级：优先独显；多独显按用户选择；核显仅兜底。"""
        dedicated = [g for g in self.gpus if g.is_dedicated]
        if dedicated:
            if self.selected_gpu_index is not None:
                for g in dedicated:
                    if g.index == self.selected_gpu_index:
                        return g
            return max(dedicated, key=lambda g: g.free_vram_gb)
        return self.gpus[0] if self.gpus else None

    def requires_manual_gpu_selection(self) -> bool:
        return len([g for g in self.gpus if g.is_dedicated]) > 1


@dataclass
class HardwareAlert:
    code: str
    severity: AlertSeverity
    title: str
    message: str
    allow_force: bool = False
    suggestion: str = ""


@dataclass
class RecommendationCard:
    param_range: str
    quant_levels: List[str]
    backend_priority: List[str]
    max_context: int
    recommended_context_range: str
    device_mode: str
    offload_layers: int
    notes: List[str] = field(default_factory=list)
    alerts: List[HardwareAlert] = field(default_factory=list)
    can_run_local_llm: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def safe_context_tokens(total_vram_gb: float) -> int:
    """用于推荐估算的当前安全上下文（不是空闲显存阈值）。"""
    vram = max(0.0, float(total_vram_gb or 0.0))
    if vram >= 16.0:
        return 8192
    if vram >= 4.0:
        return 4096
    return 2048


def estimate_kv_cache_gb(param_billions: float, context_tokens: int) -> float:
    """按参数量与安全上下文估算 KV 缓存（GB）；只用于推荐，不是运行时实测。"""
    param_b = max(0.0, float(param_billions or 0.0))
    return max(FIT_PARAMS["kv_min_gb"], param_b * int(context_tokens) * FIT_PARAMS["kv_gb_per_billion_per_token"])


# 估算参数集中可调，出处/含义写在这里；真实占用以 llama.cpp 实测回写为准。
FIT_PARAMS = {
    # 2026-12-22 用真机 llama.cpp 日志校准：Qwen2.5-7B Q4_K_M / 4096 上下文
    # 实测 KV 224 MiB≈0.219GB（7×4096×8e-6），原 3.5e-5 偏保守约 4.5 倍。
    "kv_gb_per_billion_per_token": 0.000008,
    "kv_min_gb": 0.05,
    "inference_buffer_gb": 1.0,
    "vram_safe_ratio": 0.90,
    "ram_safe_ratio": 0.90,
    "interval_ratio": 0.05,
    "uncertain_interval_ratio": 0.15,
    # 部分 offload 时显卡端计算缓冲（llama.cpp 日志实测 193 MiB≈0.19GB，取 0.6GB 留余量）。
    "ngl_compute_buffer_gb": 0.6,
    # 部分 offload 只用显存安全线的 85%，给驱动/桌面留空间。
    "ngl_partial_safe_ratio": 0.85,
    # 共享内存（核显）默认不得显示绿色；只有实测生成速度达到该阈值才可升为推荐。
    "shared_min_green_tps": 8.0,
}


def evaluate_model_fit(
    *,
    total_vram_gb: float,
    total_ram_gb: float,
    weight_gb: float,
    param_billions: float,
    context_tokens: Optional[int] = None,
    overhead_gb: float = FIT_PARAMS["inference_buffer_gb"],
    measured: Optional[Dict[str, Any]] = None,
    architecture: str = "",
    suffix: str = "",
) -> Dict[str, Any]:
    """统一判定：总显存/总内存给出区间，不按空闲显存定等级。

    估算 = 实际权重大小 + KV缓存(按上下文) + 推理缓冲余量；区间 ±5%。
    MoE/未知架构把区间放宽到 ±15% 并标注“估算”。有实测时优先实测值。
    """
    vram = max(0.0, float(total_vram_gb or 0.0))
    ram = max(0.0, float(total_ram_gb or 0.0))
    shared = vram <= 0.0
    context = int(context_tokens or safe_context_tokens(vram))
    kv = estimate_kv_cache_gb(param_billions, context)
    is_moe = any(k in str(architecture or "").lower() for k in ("moe", "mixture", "专家"))
    uncertainty = FIT_PARAMS["uncertain_interval_ratio"] if is_moe else FIT_PARAMS["interval_ratio"]
    overhead = float(overhead_gb or 0.0)
    measured_total = None
    if measured:
        try:
            measured_total = max(0.0, float(measured.get("measured_total_gb")))
        except (TypeError, ValueError):
            measured_total = None
    if measured_total is not None:
        point = measured_total + overhead
        low = high = point
        uncertainty = 0.0
        kv = 0.0
    else:
        point = float(weight_gb or 0.0) + kv + overhead
        low, high = point * (1.0 - uncertainty), point * (1.0 + uncertainty)
    green_limit = (ram if shared else vram) * FIT_PARAMS["vram_safe_ratio"]
    memory_limit = ram if shared else (vram + ram * FIT_PARAMS["ram_safe_ratio"])
    if high <= green_limit:
        level, base_label, color = "green", "推荐 · 流畅运行", "#3FB950"
    elif low <= memory_limit:
        if shared or low <= vram:
            level, base_label, color = "critical", "可以运行，上下文开大时速度会变慢", "#93C5FD"
        else:
            level, base_label, color = "amber", "可以运行，速度较慢", "#D29922"
    else:
        level, base_label, color = "red", "不推荐，内存可能不足", "#F85149"
    label = base_label
    if measured_total is not None:
        label += "（已实测）"
    elif is_moe:
        label += "（估算）"
    if shared:
        label += "（使用共享内存）"
    # 共享内存（核显）默认不显示绿色：只有实测生成速度达标才可升为推荐。
    measured_tps = (measured or {}).get("tokens_per_second") if measured else None
    if shared and level == "green":
        try:
            fast_enough = measured_tps is not None and float(measured_tps) >= FIT_PARAMS["shared_min_green_tps"]
        except (TypeError, ValueError):
            fast_enough = False
        if not fast_enough:
            level, color = "amber", "#D29922"
            label = "可以运行，速度较慢（使用共享内存）"
    if suffix:
        label += suffix
    return {
        "level": level,
        "label": label,
        "color": color,
        "estimated_gb": round(point, 2),
        "estimated_low_gb": round(low, 2),
        "estimated_high_gb": round(high, 2),
        "weight_gb": round(float(weight_gb or 0.0), 2),
        "kv_cache_gb": round(kv, 2),
        "overhead_gb": overhead,
        "safe_context_tokens": context,
        "total_vram_gb": vram,
        "total_ram_gb": ram,
        "shared_memory": shared,
        "measured": measured_total is not None,
        "measured_total_gb": round(float(measured_total), 2) if measured_total is not None else None,
        "tokens_per_second": (measured or {}).get("tokens_per_second") if measured else None,
        "interval_ratio": uncertainty,
        "architecture_uncertain": is_moe,
        "green_limit_gb": round(green_limit, 2),
        "memory_limit_gb": round(memory_limit, 2),
    }


def _hardware_signature(profile: HardwareProfile) -> Dict[str, Any]:
    gpu = profile.get_primary_gpu()
    dedicated = bool(gpu and gpu.is_dedicated and gpu.total_vram_gb > 0)
    driver = str(getattr(gpu, "driver_version", "") or "") if gpu else ""
    major = _parse_driver_major(driver)
    return {
        "gpu": (gpu.name if dedicated else "shared/CPU"),
        "total_vram_gb": round(float(gpu.total_vram_gb), 2) if dedicated else 0.0,
        "driver_major": round(float(major), 2) if dedicated else 0.0,
        "total_ram_gb": round(float(profile.total_ram_gb), 1),
    }


_LAYER_FALLBACK_TABLE = (
    (2.0, 28), (4.0, 36), (9.0, 32), (16.0, 48), (35.0, 64), (float("inf"), 80),
)


def model_layer_count(model_path: Any = "", *, param_billions: float = 0.0) -> tuple:
    """返回 (层数, 是否估算)。优先读 GGUF 的 *.block_count，读不到才按参数量估。"""
    path = Path(str(model_path)) if str(model_path or "").strip() else None
    if path is not None and path.is_file() and path.suffix.lower() == ".gguf":
        try:
            from perchlm.core.model_capabilities import read_gguf_metadata

            meta = read_gguf_metadata(path)
            arch = str(meta.get("general.architecture") or "")
            for key in (f"{arch}.block_count", "block_count", "general.block_count"):
                try:
                    value = int(meta.get(key) or 0)
                except (TypeError, ValueError):
                    value = 0
                if value > 0:
                    return value, False
        except Exception:
            pass
    param = float(param_billions or 0.0)
    for limit, layers in _LAYER_FALLBACK_TABLE:
        if param <= limit:
            return layers, True
    return 80, True


def offload_ladder(total_layers: int) -> List[int]:
    """全量启动失败后的阶梯：100% → 75% → 50% → CPU(0)，去重降序。"""
    layers = max(0, int(total_layers or 0))
    if layers <= 0:
        return [0]
    steps = [layers, int(round(layers * 0.75)), int(round(layers * 0.5)), 0]
    ordered: List[int] = []
    for step in steps:
        step = max(0, min(layers, int(step)))
        if step not in ordered:
            ordered.append(step)
    return ordered


def compute_offload_plan(
    profile: HardwareProfile,
    *,
    model_path: Any = "",
    weight_gb: Optional[float] = None,
    param_billions: float = 0.0,
    context_tokens: Optional[int] = None,
    total_layers: Optional[int] = None,
    manual_ngl: Optional[int] = None,
) -> Dict[str, Any]:
    """-ngl 推荐：与 evaluate_model_fit 同源，按总显存判定，空闲显存不参与。

    能全量进显存就全量；装不下按显存可容纳比例算并留安全余量；装不下显存但有
    内存就到内存；都不够才 0 层（CPU）。manual_ngl 为高级模式手动值时原样尊重。
    """
    gpu = profile.get_primary_gpu()
    dedicated = bool(gpu and gpu.is_dedicated and float(gpu.total_vram_gb or 0.0) > 0.0)
    vram = float(gpu.total_vram_gb) if dedicated else 0.0
    ctx = int(context_tokens or safe_context_tokens(vram))
    if weight_gb is None:
        p = Path(str(model_path)) if str(model_path or "").strip() else None
        weight_gb = (float(p.stat().st_size) / (1024 ** 3)) if (p is not None and p.is_file()) else 0.0
    if total_layers is None:
        layers, layers_estimated = model_layer_count(model_path, param_billions=param_billions)
    else:
        layers, layers_estimated = max(1, int(total_layers)), False
    fit = evaluate_model_fit(
        total_vram_gb=vram, total_ram_gb=profile.total_ram_gb,
        weight_gb=float(weight_gb or 0.0), param_billions=float(param_billions or 0.0),
        context_tokens=ctx,
    )
    kv = float(fit["kv_cache_gb"])
    weight = float(weight_gb or 0.0)
    if manual_ngl is not None and int(manual_ngl) >= 0:
        ngl = min(layers, int(manual_ngl))
        mode = "manual"
        reason = f"按高级模式手动指定 {ngl} 层（共 {layers} 层），自动推荐不覆盖。"
    elif not dedicated:
        ngl = 0
        mode = "cpu"
        reason = "没有独立显卡，使用共享内存/CPU 运行，不设置 GPU 卸载层数。"
    elif fit["level"] == "green":
        ngl = layers
        mode = "full"
        reason = (
            f"模型估算 {fit['estimated_gb']} GB，可全部放进 {vram:.1f} GB 显存，"
            f"{layers} 层全部交给显卡。"
        )
    elif fit["level"] == "red":
        ngl = 0
        mode = "cpu"
        reason = f"模型估算 {fit['estimated_gb']} GB，显存和内存都不够，只能用 CPU 运行（速度很慢）。"
    else:
        budget = vram * FIT_PARAMS["ngl_partial_safe_ratio"] - FIT_PARAMS["ngl_compute_buffer_gb"]
        per_layer = (weight + kv) / layers if layers > 0 else 0.0
        ngl = int(budget // per_layer) if (per_layer > 0 and budget > 0) else 0
        ngl = max(0, min(layers, ngl))
        if ngl >= layers:
            ngl, mode = layers, "full"
            reason = f"模型估算 {fit['estimated_gb']} GB，按比例计算可全量放进显存，{layers} 层全部交给显卡。"
        elif ngl <= 0:
            mode = "cpu"
            reason = f"模型估算 {fit['estimated_gb']} GB，显存放不下可用层数，改用内存+CPU 运行（速度会变慢）。"
        else:
            mode = "partial"
            reason = (
                f"模型估算 {fit['estimated_gb']} GB，显存放不下全部 {layers} 层，"
                f"先放 {ngl} 层到显卡，其余用内存（速度会变慢）。"
            )
    return {
        "ngl": int(ngl),
        "total_layers": int(layers),
        "layers_estimated": bool(layers_estimated),
        "full": bool(ngl >= layers and layers > 0),
        "mode": mode,
        "reason": reason,
        "fit": fit,
        "context_tokens": ctx,
        "weight_gb": round(weight, 2),
        "kv_cache_gb": round(kv, 2),
        "total_vram_gb": round(vram, 2),
        "shared_memory": not dedicated,
        "ladder": offload_ladder(layers),
    }


def dual_offload_plan(
    profile: HardwareProfile,
    main_model: Dict[str, Any],
    sub_model: Dict[str, Any],
) -> Dict[str, Any]:
    """双模型合并预算：优先保证主模型全量，剩余显存才给子模型；不够则子模型走 CPU。"""
    main_plan = compute_offload_plan(profile, **main_model)
    gpu = profile.get_primary_gpu()
    dedicated = bool(gpu and gpu.is_dedicated and float(gpu.total_vram_gb or 0.0) > 0.0)
    sub_plan = compute_offload_plan(profile, manual_ngl=0, **sub_model)
    if not dedicated:
        return {"main": main_plan, "sub": sub_plan, "strategy": "无独显：两者都走共享内存/CPU"}
    main_fit = main_plan["fit"]
    sub_fit = compute_offload_plan(profile, **sub_model)["fit"]
    safe_line = float(gpu.total_vram_gb) * FIT_PARAMS["vram_safe_ratio"]
    leftover = safe_line - float(main_fit["estimated_high_gb"])
    if main_plan["full"] and leftover >= float(sub_fit["estimated_high_gb"]):
        sub_plan = compute_offload_plan(profile, **sub_model)
        if sub_plan["full"]:
            strategy = "主模型与子模型都可全量放进显存"
        else:
            strategy = "主模型全量进显存，子模型按剩余显存部分卸载，其余用内存"
    elif main_plan["full"]:
        sub_plan = compute_offload_plan(profile, manual_ngl=0, **sub_model)
        strategy = "主模型全量进显存，子模型放 CPU（避免抢显存）"
    else:
        sub_plan = compute_offload_plan(profile, manual_ngl=0, **sub_model)
        strategy = "主模型本身无法全量，子模型一律走 CPU"
    return {
        "main": main_plan,
        "sub": sub_plan,
        "strategy": strategy,
        "safe_line_gb": round(safe_line, 2),
        "leftover_gb": round(leftover, 2),
    }


def fit_details_text(fit: Dict[str, Any]) -> str:
    """判定依据（供卡片/顶部 tooltip，高级模式可见）。"""
    if fit.get("shared_memory"):
        capacity = f"共享内存（系统总内存 {fit.get('total_ram_gb', 0):.1f} GB）"
    else:
        capacity = f"总显存 {fit.get('total_vram_gb', 0):.1f} GB"
    if fit.get("measured"):
        basis = f"已实测：llama.cpp 报告占用 {fit.get('measured_total_gb')} GB (+1 GB 余量)"
    else:
        basis = f"估算 {fit.get('estimated_low_gb')}–{fit.get('estimated_high_gb')} GB（权重 {fit.get('weight_gb')} + KV {fit.get('kv_cache_gb')} + 1 GB 余量）"
    lines = [basis, capacity + f"，上下文 {fit.get('safe_context_tokens')}"]
    if fit.get("architecture_uncertain"):
        lines.append("特殊架构/MoE 无法精确估算，已按较宽区间标注为估算。")
    if fit.get("tokens_per_second"):
        lines.append(f"最近实测生成速度 {float(fit['tokens_per_second']):.1f} tokens/s。")
    lines.append("等级只作建议，不拦截下载、选择或运行。")
    return "\n".join(lines)


class FitMeasurementStore:
    """本地实测回写：模型文件 + 上下文 + 后端 + -ngl/offload 层数 + 硬件签名匹配才复用。

    部分卸载（-ngl 20）与全量卸载（-ngl 28）是不同的实测结论，不能互相代表；
    旧记录没有层数字段（视为 -1）也不会被全量配置复用。
    """

    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = Path(path) if path else (Path.home() / ".perchlm" / "hardware_fit_measurements.json")

    def _load(self) -> List[Dict[str, Any]]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            return raw if isinstance(raw, list) else []
        except Exception:
            return []

    def record(
        self,
        *,
        model_path: str,
        context_tokens: int,
        backend: str,
        profile: HardwareProfile,
        measured_total_gb: float,
        measured_vram_gb: Optional[float] = None,
        tokens_per_second: Optional[float] = None,
        offload_layers: int = -1,
        offload_backend: str = "",
        total_layers: int = 0,
    ) -> Dict[str, Any]:
        p = Path(str(model_path))
        st = p.stat() if p.is_file() else None
        item = {
            "model_path": str(p), "filename": p.name,
            "file_size": int(st.st_size) if st else 0, "file_mtime_ns": int(st.st_mtime_ns) if st else 0,
            "context_tokens": int(context_tokens), "backend": str(backend),
            "offload_layers": int(offload_layers),
            "offload_backend": str(offload_backend or ""),
            "total_layers": int(total_layers or 0),
            "hardware": _hardware_signature(profile),
            "measured_total_gb": round(float(measured_total_gb), 3),
            "measured_vram_gb": round(float(measured_vram_gb), 3) if measured_vram_gb is not None else None,
            "tokens_per_second": round(float(tokens_per_second), 3) if tokens_per_second is not None else None,
            "captured_at": dt_safe_iso(),
        }
        rows = self._load()
        if tokens_per_second is None:
            for old in reversed(rows):
                if (
                    str(old.get("filename", "")).lower() == item["filename"].lower()
                    and old.get("context_tokens") == item["context_tokens"]
                    and old.get("backend") == item["backend"]
                    and int(old.get("offload_layers", -1)) == item["offload_layers"]
                    and str(old.get("offload_backend", "")) == item["offload_backend"]
                    and int(old.get("total_layers", 0)) == item["total_layers"]
                    and old.get("hardware") == item["hardware"]
                    and old.get("tokens_per_second") is not None
                ):
                    item["tokens_per_second"] = old.get("tokens_per_second")
                    break
        rows = [r for r in rows if not (
            str(r.get("filename", "")).lower() == item["filename"].lower() and r.get("context_tokens") == item["context_tokens"]
            and r.get("backend") == item["backend"] and r.get("hardware") == item["hardware"]
            and int(r.get("offload_layers", -1)) == item["offload_layers"]
            and str(r.get("offload_backend", "")) == item["offload_backend"]
            and int(r.get("total_layers", 0)) == item["total_layers"]
        )]
        rows.append(item)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(rows[-100:], ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.path)
        except Exception:
            pass
        return item

    def lookup(
        self, *, filename: str, context_tokens: int, backend: str, profile: HardwareProfile,
        model_path: str = "", offload_layers: Optional[int] = None, offload_backend: Optional[str] = None,
        total_layers: Optional[int] = None,
    ) -> Optional[Dict[str, Any]]:
        hw = _hardware_signature(profile)
        size = mtime = None
        if model_path and Path(model_path).is_file():
            st = Path(model_path).stat()
            size, mtime = int(st.st_size), int(st.st_mtime_ns)
        for item in reversed(self._load()):
            if str(item.get("filename", "")).lower() != str(filename).lower() or item.get("hardware") != hw:
                continue
            if int(item.get("context_tokens", 0)) != int(context_tokens):
                continue
            if str(item.get("backend", "")) != str(backend):
                continue
            if offload_layers is not None:
                want = int(offload_layers)
                got = int(item.get("offload_layers", -1))
                if got != want:
                    # 允许“都是全量卸载”跨层数命名差异（GGUF 实际层数 vs 文件名估算层数）
                    both_full = (
                        total_layers is not None
                        and want >= int(total_layers)
                        and int(item.get("total_layers", 0)) > 0
                        and got >= int(item.get("total_layers", 0))
                    )
                    if not both_full:
                        continue
            if offload_backend is not None and str(item.get("offload_backend", "")) != str(offload_backend):
                continue
            if size is not None and (int(item.get("file_size", 0)) != size or int(item.get("file_mtime_ns", 0)) != mtime):
                continue
            return item
        return None


def dt_safe_iso() -> str:
    import datetime as _dt
    return _dt.datetime.now().isoformat(timespec="seconds")


DEFAULT_FIT_MEASUREMENTS = FitMeasurementStore()


def parse_llama_memory_log(log_path: Any) -> Optional[Dict[str, Any]]:
    """解析 llama.cpp -lv 5 日志中的真实设备/主机内存占用（字节→GiB）。"""
    try:
        text = Path(log_path).read_text(encoding="utf-8", errors="replace")
    except Exception:
        return None
    total_bytes = host_bytes = device_bytes = 0
    for line in text.splitlines():
        if '"memory":' not in line or '"devices":' not in line:
            continue
        try:
            start = line.index('"memory":') + len('"memory":')
            memory_obj, _ = json.JSONDecoder().raw_decode(line[start:].lstrip())
            for dev in memory_obj.get("devices", []):
                used = sum(int(dev.get(k, 0) or 0) for k in ("model", "context", "compute"))
                total_bytes += used
                if dev.get("kind") == "host":
                    host_bytes += used
                else:
                    device_bytes += used
        except Exception:
            continue
    if total_bytes <= 0:
        match = re.findall(r"projected to use (\d+(?:\.\d+)?) MiB of device memory", text)
        if not match:
            return None
        device_bytes = int(float(match[-1]) * 1024 * 1024)
        total_bytes = device_bytes
    gib = float(1024 ** 3)
    return {
        "measured_total_gb": round(total_bytes / gib, 3),
        "measured_vram_gb": round(device_bytes / gib, 3),
        "measured_host_gb": round(host_bytes / gib, 3),
        "source": "llama.cpp memory report",
    }


def record_llama_measurement(
    profile: HardwareProfile,
    *,
    model_path: str,
    context_tokens: int,
    backend: str = "llama.cpp",
    log_path: Any,
    tokens_per_second: Optional[float] = None,
    store: Optional[FitMeasurementStore] = None,
    offload_layers: int = -1,
    offload_backend: str = "",
    total_layers: int = 0,
) -> Optional[Dict[str, Any]]:
    parsed = parse_llama_memory_log(log_path)
    if not parsed:
        return None
    target = store or DEFAULT_FIT_MEASUREMENTS
    return target.record(
        model_path=model_path, context_tokens=int(context_tokens), backend=backend,
        profile=profile, measured_total_gb=parsed["measured_total_gb"],
        measured_vram_gb=parsed["measured_vram_gb"], tokens_per_second=tokens_per_second,
        offload_layers=int(offload_layers), offload_backend=str(offload_backend or ""),
        total_layers=int(total_layers or 0),
    )


def dual_model_fit(
    profile: HardwareProfile,
    models: List[tuple],
    *,
    context_tokens: Optional[int] = None,
) -> Dict[str, Any]:
    """合并两个模型的总占用再判定（不各自判推荐）。models=[(weight_gb,param_b), ...]."""
    params = [float(m[1] or 0.0) for m in models]
    weights = sum(float(m[0] or 0.0) for m in models)
    gpu = profile.get_primary_gpu()
    vram = gpu.total_vram_gb if (gpu and gpu.is_dedicated) else 0.0
    result = evaluate_model_fit(
        total_vram_gb=vram, total_ram_gb=profile.total_ram_gb,
        weight_gb=weights, param_billions=sum(params),
        context_tokens=context_tokens, suffix="（双模型合计）",
    )
    result["components"] = [{"weight_gb": round(float(m[0] or 0.0), 2), "param_billions": float(m[1] or 0.0)} for m in models]
    return result


def model_spec_from_path(path: str) -> tuple:
    p = Path(str(path))
    size = float(p.stat().st_size) / (1024 ** 3) if p.is_file() else 0.0
    match = re.search(r"(\d+(?:\.\d+)?)\s*B(?:[-_ ]|$)", p.name, re.IGNORECASE)
    param = float(match.group(1)) if match else 0.0
    return size, param


def recommended_param_range(profile: HardwareProfile) -> str:
    """从与模型卡片完全相同的判定得到绿色推荐档位，供顶部/详情共用。"""
    from perchlm.core.market import BUILTIN_CATALOG

    green: List[float] = []
    amber: List[float] = []
    for item in BUILTIN_CATALOG:
        label, _color = item.hardware_fit_status(profile)
        if label.startswith("推荐"):
            green.append(float(item.param_b_num or 0.0))
        elif label.startswith("可运行"):
            amber.append(float(item.param_b_num or 0.0))
    if green:
        top = max(green)
        if top <= 3.0:
            return "1B-3B"
        if top <= 7.0:
            return "1B-7B"
        if top <= 14.0:
            return "1B-14B"
        if top <= 32.0:
            return "1B-32B"
        return "1B-70B"
    if amber:
        return "可运行小模型（速度稍慢）"
    return "暂不推荐"


def vram_status_hint(profile: HardwareProfile) -> str:
    """只用于顶部当前状态提示；不参与任何推荐等级。"""
    gpu = profile.get_primary_gpu()
    if gpu and gpu.is_dedicated and gpu.total_vram_gb > 0:
        total = max(0.1, float(gpu.total_vram_gb))
        free = max(0.0, min(float(gpu.free_vram_gb), total))
        used = total - free
        if used / total >= 0.35 or used >= 2.0:
            return "当前显存被其他程序占用较多，运行大模型前建议关闭游戏/浏览器。"
        return f"当前显存剩余 {free:.1f} GB / 总计 {total:.1f} GB · 当前状态正常。"
    return f"当前空闲内存 {profile.free_ram_gb:.1f} GB / 总计 {profile.total_ram_gb:.1f} GB。"


def _parse_driver_major(driver_version: str) -> float:
    """解析 NVIDIA 驱动主版本号（如 '551.86' -> 551.86）。"""
    if not driver_version:
        return 0.0
    parts = driver_version.strip().split(".")
    try:
        if len(parts) >= 2:
            return float(f"{parts[0]}.{parts[1]}")
        return float(parts[0])
    except ValueError:
        return 0.0


class HardwareDetector:
    """本地硬件采集器（支持 Windows 原生探测与跨平台降级/单元测试注入）。"""

    MIN_NVIDIA_DRIVER = 525.60  # CUDA 12 基础驱动门槛

    def collect(self, target_model_dir: Optional[str] = None) -> HardwareProfile:
        cpu_model = platform.processor() or platform.machine() or "Unknown CPU"
        logical_threads = os.cpu_count() or 1
        physical_cores = max(1, logical_threads // 2)
        total_ram_gb, free_ram_gb = self._probe_memory()
        gpus = self._probe_gpus()
        disks = self._probe_disks(target_model_dir)

        profile = HardwareProfile(
            os_name=platform.system(),
            os_version=platform.version(),
            cpu_model=cpu_model,
            cpu_physical_cores=physical_cores,
            cpu_logical_threads=logical_threads,
            total_ram_gb=round(total_ram_gb, 2),
            free_ram_gb=round(free_ram_gb, 2),
            gpus=gpus,
            disks=disks,
        )
        primary = profile.get_primary_gpu()
        if primary and primary.is_dedicated:
            profile.selected_gpu_index = primary.index
        return profile

    def _probe_memory(self) -> tuple[float, float]:
        try:
            import psutil  # type: ignore

            vm = psutil.virtual_memory()
            return vm.total / (1024 ** 3), vm.available / (1024 ** 3)
        except Exception:
            # Linux /proc/meminfo 兜底
            meminfo = Path("/proc/meminfo")
            if meminfo.exists():
                vals: Dict[str, int] = {}
                for line in meminfo.read_text(encoding="utf-8", errors="ignore").splitlines():
                    if ":" in line:
                        k, v = line.split(":", 1)
                        num = v.strip().split()[0]
                        if num.isdigit():
                            vals[k] = int(num)
                total = vals.get("MemTotal", 0) / (1024 ** 2)
                avail = vals.get("MemAvailable", vals.get("MemFree", 0)) / (1024 ** 2)
                return total, avail
            return 8.0, 4.0

    def _probe_gpus(self) -> List[GpuInfo]:
        gpus: List[GpuInfo] = []
        # 1. 尝试通过 nvidia-smi 检测 NVIDIA 独显与 CUDA 驱动
        if shutil.which("nvidia-smi"):
            try:
                cmd = [
                    "nvidia-smi",
                    "--query-gpu=index,name,memory.total,memory.free,driver_version",
                    "--format=csv,noheader,nounits",
                ]
                out = subprocess.check_output(cmd, text=True, timeout=5, **hidden_kwargs())
                for line in out.strip().splitlines():
                    parts = [p.strip() for p in line.split(",")]
                    if len(parts) >= 5:
                        idx = int(parts[0])
                        name = parts[1]
                        total_gb = round(float(parts[2]) / 1024.0, 2)
                        free_gb = round(float(parts[3]) / 1024.0, 2)
                        drv = parts[4]
                        gpus.append(
                            GpuInfo(
                                index=idx,
                                name=name,
                                vendor=GpuVendor.NVIDIA,
                                is_dedicated=True,
                                total_vram_gb=total_gb,
                                free_vram_gb=free_gb,
                                driver_version=drv,
                                cuda_available=_parse_driver_major(drv) >= self.MIN_NVIDIA_DRIVER,
                                directml_available=(platform.system() == "Windows"),
                            )
                        )
            except Exception:
                pass
        return gpus

    def _probe_disks(self, target_dir: Optional[str] = None) -> List[DiskInfo]:
        path = target_dir or str(Path.home())
        try:
            usage = shutil.disk_usage(path)
            return [
                DiskInfo(
                    mount_point=str(Path(path).anchor or "/"),
                    free_gb=round(usage.free / (1024 ** 3), 2),
                    total_gb=round(usage.total / (1024 ** 3), 2),
                    disk_type=DiskType.SSD,
                )
            ]
        except Exception:
            return []


class HardwareRecommendationEngine:
    """硬件硬性阻断校验与分级推荐引擎（严格对齐表 1 与表 2）。"""

    MIN_NVIDIA_DRIVER = 525.60

    def evaluate_hard_rules(
        self,
        profile: HardwareProfile,
        *,
        estimated_download_gb: Optional[float] = None,
        target_disk: Optional[DiskInfo] = None,
        estimated_model_load_gb: Optional[float] = None,
        estimated_kv_cache_gb: float = 0.0,
    ) -> List[HardwareAlert]:
        """3.3 表 1：全部 6 条硬性阻断与告警规则（优先级高于分级推荐）。"""
        alerts: List[HardwareAlert] = []
        disk = target_disk or (profile.disks[0] if profile.disks else None)

        # 规则 1：模型预估文件大小 > 目标盘剩余空间 -> 阻断下载
        if estimated_download_gb is not None and disk is not None:
            if estimated_download_gb > disk.free_gb:
                alerts.append(
                    HardwareAlert(
                        code="DISK_SPACE_INSUFFICIENT",
                        severity=AlertSeverity.BLOCK,
                        title="磁盘剩余空间不足，已阻断下载",
                        message=(
                            f"模型预估大小 {estimated_download_gb:.2f} GB，超过目标盘 "
                            f"{disk.mount_point} 当前剩余空间 {disk.free_gb:.2f} GB。"
                        ),
                        allow_force=False,
                        suggestion="请前往“设置 -> 下载设置”更换剩余空间充足的磁盘目录。",
                    )
                )

        # 规则 2：预估加载占用（模型权重 + 上下文缓存）> 可用显存 + 可用内存 -> 红色高风险，允许强制启动
        primary_gpu = profile.get_primary_gpu()
        avail_vram = (
            primary_gpu.free_vram_gb
            if (primary_gpu and primary_gpu.is_dedicated)
            else 0.0
        )
        if estimated_model_load_gb is not None:
            total_load = estimated_model_load_gb + estimated_kv_cache_gb
            total_avail = avail_vram + profile.free_ram_gb
            if total_load > total_avail:
                alerts.append(
                    HardwareAlert(
                        code="LIKELY_OOM",
                        severity=AlertSeverity.CRITICAL,
                        title="极高内存溢出（OOM）风险",
                        message=(
                            f"预估加载占用 {total_load:.2f} GB（权重 {estimated_model_load_gb:.2f} GB + "
                            f"上下文缓存 {estimated_kv_cache_gb:.2f} GB），已超出可用显存与空闲内存总和 "
                            f"{total_avail:.2f} GB，加载极大概率发生 OOM 崩溃。"
                        ),
                        allow_force=True,
                        suggestion="建议改用更低量化版本（如 Q4_K_M / Q3_K_M）或缩小上下文长度。",
                    )
                )

            # 规则 6：需要 offload 到内存，且预估内存占用 + 当前占用 > 总内存 90% -> 高风险提示
            if total_load > avail_vram and profile.total_ram_gb > 0:
                offload_ram_needed = total_load - avail_vram
                current_ram_used = max(0.0, profile.total_ram_gb - profile.free_ram_gb)
                projected_ram_ratio = (current_ram_used + offload_ram_needed) / profile.total_ram_gb
                if projected_ram_ratio > 0.90:
                    alerts.append(
                        HardwareAlert(
                            code="RAM_PRESSURE_OVER_90",
                            severity=AlertSeverity.CRITICAL,
                            title="系统内存压力过大（预计超 90%）",
                            message=(
                                f"模型需卸载 {offload_ram_needed:.2f} GB 至内存，叠加当前已用内存后占用率将达 "
                                f"{projected_ram_ratio * 100:.1f}%，可能导致系统卡死。"
                            ),
                            allow_force=True,
                            suggestion="建议缩小模型参数量、降低量化等级或缩减上下文窗口。",
                        )
                    )

        # 规则 3：模型保存路径为 HDD -> 黄色警告
        if disk is not None and disk.disk_type == DiskType.HDD:
            alerts.append(
                HardwareAlert(
                    code="HDD_STORAGE_WARNING",
                    severity=AlertSeverity.WARNING,
                    title="模型存储位于机械硬盘（HDD）",
                    message="机械硬盘读取速度较慢，模型加载耗时长且易造成推理卡顿。",
                    allow_force=True,
                    suggestion="建议将模型库迁移至 NVMe 或 SATA SSD 分区。",
                )
            )

        # 规则 4：NVIDIA 显卡但驱动版本过低 -> 自动降级推荐 DirectML 或 CPU
        if (
            primary_gpu
            and primary_gpu.vendor == GpuVendor.NVIDIA
            and primary_gpu.is_dedicated
            and (
                not primary_gpu.cuda_available
                or (
                    primary_gpu.driver_version
                    and _parse_driver_major(primary_gpu.driver_version) < self.MIN_NVIDIA_DRIVER
                )
            )
        ):
            alerts.append(
                HardwareAlert(
                    code="NVIDIA_DRIVER_TOO_OLD",
                    severity=AlertSeverity.WARNING,
                    title="NVIDIA 显卡驱动版本过低，已自动降级",
                    message=(
                        f"当前驱动版本（{primary_gpu.driver_version or '未知'}）低于 CUDA 最低要求 "
                        f"（{self.MIN_NVIDIA_DRIVER}），GPU 加速可能失效，已自动降级推荐 DirectML 或 CPU。"
                    ),
                    allow_force=True,
                    suggestion="请前往 NVIDIA 官网升级最新 Game Ready 或 Studio 驱动程序。",
                )
            )

        # 规则 5：整机空闲内存 < 4 GB -> 全局红色警告
        if profile.free_ram_gb < 4.0:
            alerts.append(
                HardwareAlert(
                    code="LOW_SYSTEM_RAM",
                    severity=AlertSeverity.CRITICAL,
                    title="整机空闲内存低于 4 GB",
                    message=(
                        f"当前系统空闲内存仅 {profile.free_ram_gb:.2f} GB，不建议在本机运行本地大模型。"
                    ),
                    allow_force=False,
                    suggestion="请关闭占用内存较高的后台程序后点击“重新检测”。",
                )
            )

        return alerts

    def _recommend_tiers(
        self,
        profile: HardwareProfile,
        *,
        target_disk: Optional[DiskInfo] = None,
    ) -> RecommendationCard:
        """生成硬件推荐卡片（整合 3.3 硬性规则 + 3.4 分级规则）。"""
        alerts = self.evaluate_hard_rules(profile, target_disk=target_disk)
        gpu = profile.get_primary_gpu()
        free_ram = profile.free_ram_gb
        total_ram = profile.total_ram_gb

        # 情况 A：NVIDIA 独显
        if gpu and gpu.vendor == GpuVendor.NVIDIA and gpu.is_dedicated:
            driver_ok = gpu.cuda_available and (
                not gpu.driver_version
                or _parse_driver_major(gpu.driver_version) >= self.MIN_NVIDIA_DRIVER
            )
            if not driver_ok:
                # 规则 4 自动降级 DirectML / CPU
                return RecommendationCard(
                    param_range="1B-3B",
                    quant_levels=["Q3_K_M", "Q4_K_M"],
                    backend_priority=["llama.cpp DirectML", "llama.cpp CPU"],
                    max_context=2048,
                    recommended_context_range="512-2048",
                    device_mode="DirectML/CPU (驱动降级)",
                    offload_layers=0,
                    notes=["驱动版本过低，已自动降级至 DirectML/CPU 模式。"],
                    alerts=alerts,
                    can_run_local_llm=(free_ram >= 4.0),
                )
            return self._recommend_nvidia_cuda(gpu.total_vram_gb, total_ram, alerts)

        # 情况 B：AMD 独显（3.4.2）
        if gpu and gpu.vendor == GpuVendor.AMD and gpu.is_dedicated:
            if gpu.rocm_available:
                card = self._recommend_nvidia_cuda(gpu.total_vram_gb, total_ram, alerts)
                card.backend_priority = [
                    b.replace("CUDA", "ROCm") for b in card.backend_priority
                ]
                card.device_mode = "AMD ROCm"
                card.notes.append("当前为 AMD ROCm 方案，整体稳定性略弱于 NVIDIA CUDA 方案。")
                return card
            return self._recommend_amd_directml(gpu.total_vram_gb, total_ram, alerts)

        # 情况 C：核显（iGPU）或纯 CPU（3.4.3，统一以空闲内存为依据）
        return self._recommend_igpu(free_ram, alerts)

    def recommend(
        self,
        profile: HardwareProfile,
        *,
        target_disk: Optional[DiskInfo] = None,
    ) -> RecommendationCard:
        """生成硬件卡；param_range 与模型卡片共用同一推荐判定。"""
        card = self._recommend_tiers(profile, target_disk=target_disk)
        try:
            card.param_range = recommended_param_range(profile)
        except Exception:
            pass
        return card

    def _recommend_nvidia_cuda(
        self, free_vram: float, free_ram: float, alerts: List[HardwareAlert]
    ) -> RecommendationCard:
        """表 2：NVIDIA 显卡（CUDA 可用）5 档分级推荐规则。"""
        if free_vram >= 24.0 and free_ram >= 16.0:
            return RecommendationCard(
                param_range="7B-70B",
                quant_levels=["Q4_K_M", "Q5_K_M", "Q6_K"],
                backend_priority=["vLLM", "llama.cpp CUDA", "Ollama"],
                max_context=32768,
                recommended_context_range="8192-32768",
                device_mode="CUDA 全量加载",
                offload_layers=-1,
                notes=["高显存配置，可稳定支持长上下文与多并发推理。"],
                alerts=alerts,
                can_run_local_llm=True,
            )
        if free_vram >= 16.0 and free_ram >= 12.0:
            return RecommendationCard(
                param_range="13B-34B",
                quant_levels=["Q4_K_M", "Q5_K_M"],
                backend_priority=["vLLM", "llama.cpp CUDA"],
                max_context=16384,
                recommended_context_range="8192-16384",
                device_mode="CUDA 全量加载",
                offload_layers=-1,
                notes=["34B 级别模型开启超长上下文时需留意显存余量。"],
                alerts=alerts,
                can_run_local_llm=True,
            )
        if free_vram >= 8.0 and free_ram >= 8.0:
            return RecommendationCard(
                param_range="7B-13B",
                quant_levels=["Q4_K_M"],
                backend_priority=["llama.cpp CUDA", "vLLM"],
                max_context=8192,
                recommended_context_range="4096-8192",
                device_mode="CUDA 主力加载",
                offload_layers=-1,
                notes=["首选 Q4_K_M 且不高于 Q5；13B 模型开启 8K 上下文需留意显存波动。"],
                alerts=alerts,
                can_run_local_llm=True,
            )
        if free_vram >= 4.0 and free_ram >= 6.0:
            return RecommendationCard(
                param_range="1B-7B",
                quant_levels=["Q4_K_M"],
                backend_priority=["llama.cpp CUDA"],
                max_context=4096,
                recommended_context_range="2048-4096",
                device_mode="CUDA + 分层 offload",
                offload_layers=20,
                notes=["首选 Q4_K_M，不推荐更高量化；7B 模型在 2K 上下文以内更稳定。"],
                alerts=alerts,
                can_run_local_llm=True,
            )
        if free_vram >= 2.0 and free_ram >= 4.0:
            return RecommendationCard(
                param_range="1B-3B",
                quant_levels=["Q3_K_M", "Q4_K_M"],
                backend_priority=["llama.cpp CUDA"],
                max_context=2048,
                recommended_context_range="512-2048",
                device_mode="CUDA + 大量 offload 至内存",
                offload_layers=8,
                notes=["需大量卸载至系统内存，生成速度会明显下降。"],
                alerts=alerts,
                can_run_local_llm=True,
            )
        return RecommendationCard(
            param_range="1B-3B",
            quant_levels=["Q2_K", "Q3_K_M"],
            backend_priority=["llama.cpp CPU", "llama.cpp DirectML"],
            max_context=1024,
            recommended_context_range="256-1024",
            device_mode="CPU / DirectML 兜底",
            offload_layers=0,
            notes=["可用显存不足 2 GB，仅适合轻量级测试。"],
            alerts=alerts,
            can_run_local_llm=(free_ram >= 4.0),
        )

    def _recommend_amd_directml(
        self, free_vram: float, free_ram: float, alerts: List[HardwareAlert]
    ) -> RecommendationCard:
        """3.4.2 AMD 仅支持 DirectML 推荐规则。"""
        base_note = "DirectML 加速性能波动较大，且部分模型架构存在兼容性不足。"
        if free_vram > 8.0:
            return RecommendationCard(
                param_range="7B",
                quant_levels=["Q4_K_M"],
                backend_priority=["llama.cpp DirectML", "Ollama"],
                max_context=4096,
                recommended_context_range="2048-4096",
                device_mode="AMD DirectML",
                offload_layers=-1,
                notes=[base_note],
                alerts=alerts,
                can_run_local_llm=(free_ram >= 4.0),
            )
        if free_vram >= 4.0:
            return RecommendationCard(
                param_range="3B-7B",
                quant_levels=["Q3_K_M", "Q4_K_M"],
                backend_priority=["llama.cpp DirectML", "llama.cpp CPU"],
                max_context=2048,
                recommended_context_range="1024-2048",
                device_mode="AMD DirectML + 内存协同",
                offload_layers=16,
                notes=[base_note],
                alerts=alerts,
                can_run_local_llm=(free_ram >= 4.0),
            )
        return RecommendationCard(
            param_range="1B-3B",
            quant_levels=["Q3_K_M"],
            backend_priority=["llama.cpp DirectML", "llama.cpp CPU"],
            max_context=1024,
            recommended_context_range="256-1024",
            device_mode="AMD DirectML 短上下文",
            offload_layers=6,
            notes=[base_note],
            alerts=alerts,
            can_run_local_llm=(free_ram >= 4.0),
        )

    def _recommend_igpu(
        self, free_ram: float, alerts: List[HardwareAlert]
    ) -> RecommendationCard:
        """3.4.3 核显（iGPU）统一以空闲内存作为判断依据。"""
        if free_ram >= 10.0:
            return RecommendationCard(
                param_range="3B",
                quant_levels=["Q4_K_M"],
                backend_priority=["llama.cpp CPU", "llama.cpp DirectML"],
                max_context=1024,
                recommended_context_range="512-1024",
                device_mode="核显/CPU 共享内存模式",
                offload_layers=0,
                notes=["核显共享系统内存，不按独立显存计算；建议运行 3B Q4 模型。"],
                alerts=alerts,
                can_run_local_llm=True,
            )
        if free_ram >= 6.0:
            return RecommendationCard(
                param_range="1B-3B",
                quant_levels=["Q3_K_M"],
                backend_priority=["llama.cpp CPU"],
                max_context=512,
                recommended_context_range="256-512",
                device_mode="核显/CPU 轻量模式",
                offload_layers=0,
                notes=["空闲内存 6-10 GB，建议运行 1B-3B Q3 模型且上下文不超过 512。"],
                alerts=alerts,
                can_run_local_llm=True,
            )
        igpu_alert = HardwareAlert(
            code="IGPU_LOW_RAM",
            severity=AlertSeverity.CRITICAL,
            title="核显模式空闲内存不足 6 GB",
            message=f"当前空闲内存 {free_ram:.2f} GB，不建议在本机运行大模型。",
            allow_force=False,
            suggestion="请释放系统内存或升级独立显卡后再试。",
        )
        all_alerts = list(alerts) + [igpu_alert]
        return RecommendationCard(
            param_range="不推荐",
            quant_levels=[],
            backend_priority=["llama.cpp CPU"],
            max_context=256,
            recommended_context_range="不推荐",
            device_mode="资源不足",
            offload_layers=0,
            notes=["核显模式下空闲内存低于 6 GB，不建议运行本地大模型。"],
            alerts=all_alerts,
            can_run_local_llm=False,
        )

    def check_dual_model_capacity(
        self,
        profile: HardwareProfile,
        model_a_load_gb: float,
        model_b_load_gb: float,
        kv_cache_each_gb: float = 0.8,
    ) -> List[HardwareAlert]:
        """4.1 双模型并排对比启动前硬件承载校验。"""
        total_weight = model_a_load_gb + model_b_load_gb
        total_kv = kv_cache_each_gb * 2
        return self.evaluate_hard_rules(
            profile,
            estimated_model_load_gb=total_weight,
            estimated_kv_cache_gb=total_kv,
        )
