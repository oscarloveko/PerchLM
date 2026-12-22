"""硬件推荐 v4.1.1 验收证据：矩阵、8GB 7B 卡片/顶部同源、双模型合并、真空载实测回写。

用法：py -3.12 tools/hardware_fit_validation.py --out-dir eval_reports/v411_hardware
只读取硬件并用内置 llama-server 临时加载一次 7B；不修改加载策略/模型文件。
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out-dir", default=str(ROOT / "eval_reports" / "v411_hardware"))
    parser.add_argument("--model", default=r"C:\Users\<用户>\.perchlm\models\Qwen\Qwen2.5-7B-Instruct\Q4_K_M\Qwen2.5-7B-Instruct-Q4_K_M.gguf")
    parser.add_argument("--port", type=int, default=11557)
    parser.add_argument("--skip-live", action="store_true")
    args = parser.parse_args()
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    from perchlm.core.hardware import (
        DEFAULT_FIT_MEASUREMENTS, FitMeasurementStore, HardwareDetector, HardwareProfile, HardwareRecommendationEngine,
        GpuInfo, GpuVendor, compute_offload_plan, dual_model_fit, evaluate_model_fit, fit_details_text, parse_llama_memory_log,
        record_llama_measurement, recommended_param_range, safe_context_tokens, vram_status_hint,
    )
    from perchlm.core.market import BUILTIN_CATALOG
    from perchlm.core.inference import BackendType, InferenceLaunchConfig

    MODELS = {"1.5B": (1.5, 1.12), "3B": (3.0, 2.10), "7B": (7.0, 4.68), "14B": (14.0, 8.99)}
    lines = ["# v4.1.1 硬件推荐验证日志（总 RAM=16GB，Q4_K_M 权重按内置市场值）", ""]
    for ctx in (4096, 16384):
        lines += [f"## 上下文 {ctx}", "| 显存 | 1.5B | 3B | 7B | 14B |", "|---|---|---|---|---|"]
        for vram in (0, 4, 6, 8, 12, 16):
            cells = []
            for name, (param, weight) in MODELS.items():
                f = evaluate_model_fit(total_vram_gb=vram, total_ram_gb=16, weight_gb=weight, param_billions=param, context_tokens=ctx)
                cells.append(f"{f['level']} {f['estimated_low_gb']}–{f['estimated_high_gb']}GB")
            lines.append(f"| {vram}GB | " + " | ".join(cells) + " |")
        lines.append("")
    lines += ["## -ngl 推荐（同一判定同源；全量优先，装不下按比例）", "| 显存 | 1.5B | 3B | 7B | 14B |", "|---|---|---|---|---|"]
    for context in (4096, 16384):
        for vram in (0, 4, 6, 8, 12, 16):
            cells = []
            for name, (param, weight) in MODELS.items():
                fake = HardwareProfile(
                    "Windows", "11", "test", 8, 16, 16.0, 16.0,
                    gpus=[GpuInfo(0, "Test GPU", GpuVendor.NVIDIA, vram > 0, float(vram), float(vram),
                                  driver_version="560.94", cuda_available=vram > 0)],
                    disks=[],
                )
                plan = compute_offload_plan(
                    fake, weight_gb=weight, param_billions=param, context_tokens=context, total_layers=None,
                )
                cells.append(f"-ngl {plan['ngl']}/{plan['total_layers']} ({plan['mode']})")
            lines.append(f"| {vram}GB·ctx{context} | " + " | ".join(cells) + " |")
    lines.append("")
    profile = HardwareDetector().collect()
    gpu = profile.get_primary_gpu()
    lines += [
        f"## 本机硬件\n- GPU: {getattr(gpu, 'name', '')} total={getattr(gpu, 'total_vram_gb', 0)}GB free={getattr(gpu, 'free_vram_gb', 0)}GB driver={getattr(gpu, 'driver_version', '')}",
        f"- RAM total={profile.total_ram_gb}GB free={profile.free_ram_gb}GB",
        f"- 提示句: {vram_status_hint(profile)}",
    ]
    card = HardwareRecommendationEngine().recommend(profile)
    qwen7 = next(m for m in BUILTIN_CATALOG if m.model_id == "qwen2.5-7b-q4")
    qwen7_label, qwen7_color = qwen7.hardware_fit_status(profile)
    lines += [
        f"- 推荐范围: {card.param_range}; recommended_param_range={recommended_param_range(profile)}",
        f"- Qwen2.5-7B Q4_K_M 市场卡片: {qwen7_label} {qwen7_color}",
        "",
    ]
    # free VRAM changes only hint: same total, free set to 7.0 vs 1.0
    p_high = copy.deepcopy(profile); p_low = copy.deepcopy(profile)
    for g, free in ((p_high.get_primary_gpu(), 7.0), (p_low.get_primary_gpu(), 1.0)):
        if g:
            g.free_vram_gb = free
    fa = evaluate_model_fit(total_vram_gb=8, total_ram_gb=16, weight_gb=4.68, param_billions=7.0, context_tokens=4096)
    lines += [
        "## 空闲显存只影响提示句", f"- 空闲 7.0GB: {vram_status_hint(p_high)}; 7B等级={fa['level']} {fa['label']}",
        f"- 空闲 1.0GB: {vram_status_hint(p_low)}; 7B等级={fa['level']} {fa['label']}", "",
        "## 双模型合并（8GB 总显存，7B+1.5B，4096 上下文）",
    ]
    dual = dual_model_fit(p_low, [(4.68, 7.0), (1.12, 1.5)], context_tokens=4096)
    lines += [f"- {dual['label']}; 估算区间 {dual['estimated_low_gb']}–{dual['estimated_high_gb']}GB; {fit_details_text(dual)}", ""]
    # Shared memory / no dedicated GPU wording check
    shared_profile = HardwareProfile("Windows", "11", "test", 8, 16, 16.0, 16.0, gpus=[GpuInfo(0, "Intel iGPU", GpuVendor.INTEL, False, 0.0, 0.0)], disks=[])
    shared_fit = evaluate_model_fit(total_vram_gb=0, total_ram_gb=16, weight_gb=4.68, param_billions=7.0, context_tokens=4096)
    lines += ["## 无独显/共享内存", f"- {shared_fit['label']}; 含显存字样={'显存' in shared_fit['label']}", ""]

    live_ok = "未测（--skip-live）"
    if not args.skip_live:
        model = Path(args.model)
        exe = ROOT / "vendor" / "llama-server.exe"
        log_path = out / "llama7b_load.log"
        if log_path.exists():
            log_path.unlink()
        # 只用现有推理配置构造命令，然后追加验证用日志参数；不改变加载策略。
        cfg = InferenceLaunchConfig(backend=BackendType.LLAMA_CPP, backend_executable=exe, model_path=model,
                                    model_format=__import__("perchlm.core.inference", fromlist=["ModelFormat"]).ModelFormat.GGUF,
                                    host="127.0.0.1", port=args.port, context_size=4096, gpu_layers=20, threads=4,
                                    api_key="perchlm_measure_key", auto_port=False, log_file=log_path)
        from perchlm.core.inference import InferenceScheduler
        sched = InferenceScheduler()
        cmd = sched.build_command(cfg)
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            ready = False
            for _ in range(120):
                time.sleep(1)
                if proc.poll() is not None:
                    break
                try:
                    req = urllib.request.Request(f"http://127.0.0.1:{args.port}/health", headers={"Authorization": "Bearer perchlm_measure_key"})
                    if urllib.request.urlopen(req, timeout=2).status == 200:
                        ready = True; break
                except Exception:
                    continue
            lines += ["## 真机加载 7B 实测回写", f"- ready={ready}; cmd={' '.join(cmd)}"]
            if ready:
                body = json.dumps({"model": "local", "messages": [{"role": "user", "content": "只回复 OK"}], "max_tokens": 8, "temperature": 0}).encode("utf-8")
                req = urllib.request.Request(f"http://127.0.0.1:{args.port}/v1/chat/completions", data=body,
                                             headers={"Authorization": "Bearer perchlm_measure_key", "Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=120) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                timings = payload.get("timings") or {}
                tps = timings.get("predicted_per_second") or timings.get("predicted_per_second")
                parsed = parse_llama_memory_log(log_path)
                store = DEFAULT_FIT_MEASUREMENTS
                rec = record_llama_measurement(profile, model_path=str(model), context_tokens=4096, log_path=log_path,
                                               tokens_per_second=float(tps) if tps else None, store=store)
                lines += [f"- llama.cpp 日志解析: {parsed}", f"- 回写记录: {rec}"]
                if rec:
                    fit = evaluate_model_fit(total_vram_gb=float(gpu.total_vram_gb), total_ram_gb=profile.total_ram_gb,
                                             weight_gb=4.68, param_billions=7.0, context_tokens=4096, measured=rec)
                    label_now, color_now = qwen7.hardware_fit_status(profile)
                    lines += [f"- 回写后判定: {fit['label']} {fit['color']}; measured={fit['measured_total_gb']}GB tps={fit['tokens_per_second']}",
                              f"- 市场卡片（默认实测缓存）: {label_now} {color_now}"]
                    live_ok = "通过"
                else:
                    live_ok = "未测：未能解析日志"
            else:
                live_ok = "未测：llama-server 未就绪"
        finally:
            if proc.poll() is None:
                proc.terminate()
                try: proc.wait(timeout=5)
                except Exception:
                    try: proc.kill()
                    except Exception: pass
    lines += ["", f"LIVE_RESULT={live_ok}"]
    (out / "validation.log").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))
    return 0 if live_ok in ("通过", "未测（--skip-live）") else 1


if __name__ == "__main__":
    raise SystemExit(main())
