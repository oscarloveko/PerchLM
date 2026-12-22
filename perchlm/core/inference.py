"""PerchLM 推理后端调度与底层报错中文翻译模块。

严格实现《PerchLM 开发总提示词》第 2.4、2.6、4.9、4.10、5 节规范：
- 内置后端：llama.cpp、vLLM、Ollama 及自定义后端路径
- 启动前校验：后端存在性校验、模型格式与后端兼容性校验、端口占用检测
- 生命周期管理：一键启动 + 端口就绪监听 + 优雅终止（防止僵尸进程残留）
- 日志分级（INFO/WARN/ERROR）与分类型存储
- 底层原始报错自动翻译为中文易懂提示并附可执行的排查建议
"""

from __future__ import annotations

import re
import socket
import subprocess
import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .hardware import RecommendationCard
from .model_capabilities import ModelCapabilities, detect_model_capabilities, plan_context_budget
from .subproc import hidden_kwargs


class BackendType(str, Enum):
    LLAMA_CPP = "llama.cpp"
    VLLM = "vLLM"
    OLLAMA = "Ollama"
    CUSTOM = "custom"


class ModelFormat(str, Enum):
    GGUF = "GGUF"
    GPTQ = "GPTQ"
    AWQ = "AWQ"
    SAFETENSORS = "Safetensors"
    UNKNOWN = "Unknown"


class LogLevel(str, Enum):
    INFO = "INFO"
    WARN = "WARN"
    ERROR = "ERROR"


# 模型格式与推理后端兼容性矩阵（2.4 兼容校验）
BACKEND_FORMAT_COMPAT: Dict[BackendType, set[ModelFormat]] = {
    BackendType.LLAMA_CPP: {ModelFormat.GGUF},
    BackendType.OLLAMA: {ModelFormat.GGUF},
    BackendType.VLLM: {ModelFormat.GPTQ, ModelFormat.AWQ, ModelFormat.SAFETENSORS},
    BackendType.CUSTOM: {ModelFormat.GGUF, ModelFormat.GPTQ, ModelFormat.AWQ, ModelFormat.SAFETENSORS},
}

_VISION_MODEL_HINTS = (
    "qwen2-vl", "qwen2.5-vl", "qwen3-vl", "-vl", "_vl", "llava", "minicpm-v",
    "internvl", "pixtral", "moondream", "vision", "multimodal", "gemma-3",
)


def looks_like_vision_model(model_path: Path | str) -> bool:
    """按文件名判断视觉模型；Qwen2.5-7B-Instruct 这类纯文本模型必须返回 False。"""
    name = Path(model_path).name.lower()
    return any(hint in name for hint in _VISION_MODEL_HINTS)


def find_mmproj_for_model(model_path: Path | str) -> Optional[Path]:
    """找同目录的视觉投影文件（mmproj）。没有 mmproj 时图片输入必然失败。"""
    model = Path(model_path)
    if not model.is_file() or not looks_like_vision_model(model):
        return None
    candidates = []
    for path in model.parent.glob("*.gguf"):
        if path.resolve() == model.resolve():
            continue
        low = path.name.lower()
        if "mmproj" in low or "projector" in low:
            candidates.append(path)
    return sorted(candidates)[0] if candidates else None


def vision_support_status(model_path: Path | str) -> Tuple[bool, str]:
    """返回当前模型是否可以发送图片，以及不可用的原因。"""
    model = Path(model_path)
    if not model.is_file():
        return False, "未选择模型文件"
    if not looks_like_vision_model(model):
        return False, "当前模型是纯文本模型，无法识别图片"
    if find_mmproj_for_model(model) is None:
        return False, "当前视觉模型缺少 mmproj 视觉投影文件，无法识别图片"
    return True, "当前模型支持图片输入"


_LLAMA_DEVICE_RE = re.compile(
    r"^\s*((?:CUDA|Vulkan|ROCm|Metal|CPU|SYCL|OpenCL|Kompute|RPC)\d*)\s*:\s*(.+?)\s*$",
    re.I,
)


def _guess_param_billions(model_path: Any) -> float:
    """从文件名猜参数量（7B/1.5B…），只用于 -ngl 估算；读不到返回 0。"""
    name = Path(str(model_path or "")).name
    match = re.search(r"(\d+(?:\.\d+)?)\s*B(?=[-_ .]|$)", name, re.IGNORECASE)
    try:
        return float(match.group(1)) if match else 0.0
    except (TypeError, ValueError):
        return 0.0


def parse_llama_devices(output: str) -> List[str]:
    """解析 llama-server --list-devices 输出中的设备名。"""
    devices: List[str] = []
    for line in (output or "").splitlines():
        match = _LLAMA_DEVICE_RE.match(line)
        if not match:
            continue
        name = match.group(1)
        if name not in devices:
            devices.append(name)
    return devices


def preferred_llama_backend(devices: List[str]) -> str:
    """按实际可用设备返回优先使用的 llama.cpp 后端。"""
    for prefix in ("CUDA", "ROCm", "Metal", "Vulkan"):
        if any(device.lower().startswith(prefix.lower()) for device in devices):
            return prefix
    return "CPU"


def probe_llama_devices(server_path: Path | str, timeout: float = 10.0) -> List[str]:
    """探测打包的 llama-server 实际支持哪些设备；失败返回空列表。"""
    server = Path(server_path)
    if not server.is_file():
        return []
    try:
        proc = subprocess.run(
            [str(server), "--list-devices"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=timeout,
            **hidden_kwargs(),
        )
    except Exception:
        return []
    return parse_llama_devices((proc.stdout or "") + "\n" + (proc.stderr or ""))


def adapt_card_to_runtime_backend(card: "RecommendationCard", devices: List[str]) -> "RecommendationCard":
    """把推荐卡里的 CUDA 标签改成打包 llama-server 实际支持的设备。"""
    if not devices:
        return card
    actual = preferred_llama_backend(devices)
    if actual == "CPU":
        card.device_mode = "CPU（未检测到可用 GPU 后端）"
        card.offload_layers = 0
        card.notes.append("打包的 llama-server 未检测到 GPU 设备，当前只能使用 CPU 推理。")
    else:
        card.device_mode = (
            card.device_mode.replace("CUDA", actual)
            .replace("ROCm", actual)
            .replace("DirectML", actual)
        )
        card.notes.append(
            f"内置 llama-server 实际检测到设备：{', '.join(devices)}；优先后端按 {actual} 显示。"
        )
    card.backend_priority = [f"llama.cpp {actual}"]
    return card


@dataclass
class TranslatedError:
    raw_error: str
    friendly_title: str
    friendly_detail: str
    troubleshooting_steps: List[str]


class ErrorTranslator:
    """将底层推理引擎原始报错翻译为中文易懂提示与可执行排查建议（5 硬性约束）。"""

    RULES: List[Tuple[str, str, str, List[str]]] = [
        (
            r"out of memory|cudaMalloc failed|CUDA error: out of memory|OOM",
            "显存或系统内存不足（OOM）",
            "当前模型权重与上下文缓存超出了显卡可用显存或系统内存上限。",
            [
                "降低量化等级（例如从 Q6_K/Q5_K_M 切换至 Q4_K_M 或 Q3_K_M）。",
                "在参数面板中将上下文长度（n_ctx）减半（如从 8192 调整为 4096）。",
                "减少 GPU 加载层数（n_gpu_layers），将部分层卸载至系统内存。",
            ],
        ),
        (
            r"address already in use|WinError 10048|bind.*failed",
            "推理服务端口被占用",
            "目标监听端口已被其他本地程序或残留的推理进程占用。",
            [
                "点击弹窗中的“自动更换可用端口”按钮。",
                "检查是否有未关闭的本地 Ollama / llama-server 进程。",
            ],
        ),
        (
            r"unsupported gguf|unknown model architecture|invalid magic",
            "模型文件格式不受支持或已损坏",
            "当前推理后端无法识别该模型架构，或模型文件下载不完整。",
            [
                "在本地模型库中对该模型执行 SHA256 完整性校验。",
                "升级内置 llama.cpp 后端至最新版本以支持新模型架构。",
            ],
        ),
        (
            r"CUDA driver version is insufficient|cublas|cudart.*\.dll",
            "NVIDIA CUDA 驱动版本过低或缺失运行库",
            "显卡驱动无法匹配当前推理引擎所需的 CUDA 版本。",
            [
                "前往 NVIDIA 官网更新至 525.60 以上版本驱动。",
                "在设备设置中临时切换为 DirectML 或 CPU 模式运行。",
            ],
        ),
    ]

    @classmethod
    def translate(cls, raw_error: str) -> TranslatedError:
        for pattern, title, detail, steps in cls.RULES:
            if re.search(pattern, raw_error, re.IGNORECASE):
                return TranslatedError(
                    raw_error=raw_error,
                    friendly_title=title,
                    friendly_detail=detail,
                    troubleshooting_steps=steps,
                )
        return TranslatedError(
            raw_error=raw_error,
            friendly_title="推理引擎运行异常",
            friendly_detail="后端进程返回了未归类的运行时错误。",
            troubleshooting_steps=[
                "开启右上角“高级模式”查看完整启动命令与原始错误日志。",
                "尝试更换为推荐的默认参数或重启软件后重试。",
            ],
        )


@dataclass
class InferenceLaunchConfig:
    backend: BackendType
    backend_executable: Path
    model_path: Path
    model_format: ModelFormat
    host: str = "127.0.0.1"
    port: int = 11435
    context_size: int = 4096
    gpu_layers: int = -1
    threads: int = 4
    # 由 AppConfig.api_key（每机随机）注入；空值时不向 llama-server 追加 --api-key
    api_key: str = ""
    mmproj_path: Optional[Path] = None
    extra_args: List[str] = field(default_factory=list)
    # 由模型能力/上下文预算计算的提示词与输出上限；0 表示未计算（用默认值）。
    prompt_char_budget: int = 0
    max_output_tokens: int = 0
    # 端口被占用时是否自动改用一个空闲端口（启动失败提示会说明新端口）。
    auto_port: bool = True
    # llama.cpp 详细日志（用于加载后回写真实内存占用，不改变加载策略）。
    log_file: Optional[Path] = None
    # 高级模式手动指定 -ngl；None 表示自动（按模型 + 总显存计算）。
    manual_gpu_layers: Optional[int] = None
    # 实际生效的卸载后端（Vulkan/CUDA/CPU），写入实测签名。
    offload_backend: str = ""
    # 自动计算出的 -ngl 计划（ngl/总层数/理由），供界面人话提示与实测签名。
    offload_plan: Dict[str, Any] = field(default_factory=dict)


@dataclass
class LogEntry:
    timestamp: float
    level: LogLevel
    message: str


def cleanup_orphan_llama_servers(api_key: str) -> List[int]:
    """结束上次被强制退出后遗留的 llama-server 子进程（启动时调用）。

    只处理：进程名含 llama-server、命令行里 `--api-key` 与本机 config.api_key
    完全一致、父进程不是活着的 PerchLM（即真正的孤儿）。不会误杀用户自己启动的
    其它 llama-server，也不会碰另一个仍开着的 PerchLM 的模型服务。
    """
    key = str(api_key or "").strip()
    if not key:
        return []
    try:
        import psutil
    except Exception:
        return []
    targets = []
    try:
        iterator = psutil.process_iter(["pid", "name", "cmdline", "ppid"])
    except Exception:
        return []
    for proc in iterator:
        try:
            name = str(proc.info.get("name") or "").lower()
            if "llama-server" not in name:
                continue
            cmd = [str(x) for x in (proc.info.get("cmdline") or [])]
            try:
                pos = cmd.index("--api-key")
            except ValueError:
                continue
            if pos + 1 >= len(cmd) or cmd[pos + 1] != key:
                continue
            ppid = proc.info.get("ppid")
            if ppid:
                try:
                    parent = psutil.Process(int(ppid))
                    if "perchlm" in str(parent.name() or "").lower():
                        continue  # 父进程是活着的 PerchLM：不是孤儿，别动
                except Exception:
                    pass  # 父进程已不存在 → 孤儿
            targets.append(proc)
        except Exception:
            continue
    killed: List[int] = []
    for proc in targets:
        try:
            pid = int(proc.info.get("pid") or proc.pid)
            proc.terminate()
            killed.append(pid)
        except Exception:
            pass
    if targets:
        try:
            _gone, alive = psutil.wait_procs(targets, timeout=2)
            for proc in alive:
                try:
                    proc.kill()
                except Exception:
                    pass
        except Exception:
            pass
    return killed


class InferenceScheduler:
    """推理后端生命周期调度器。"""

    def __init__(self) -> None:
        self._process: Optional[subprocess.Popen] = None
        self.active_config: Optional[InferenceLaunchConfig] = None
        self.logs: List[LogEntry] = []

    def is_running(self) -> bool:
        """当前受管推理子进程是否仍然存活。"""
        return self._process is not None and self._process.poll() is None

    @staticmethod
    def is_port_in_use(host: str, port: int) -> bool:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.5)
            return s.connect_ex((host, port)) == 0

    @classmethod
    def find_available_port(cls, host: str = "127.0.0.1", start_port: int = 11435) -> int:
        for port in range(start_port, start_port + 100):
            if not cls.is_port_in_use(host, port):
                return port
        raise RuntimeError("未找到可用的本地监听端口（11435-11534 均被占用）")

    @staticmethod
    def check_compatibility(backend: BackendType, model_format: ModelFormat) -> Tuple[bool, str]:
        """2.4 兼容校验：启动前拦截不匹配的格式与后端组合。"""
        supported = BACKEND_FORMAT_COMPAT.get(backend, set())
        if model_format in supported:
            return True, "格式与后端兼容"
        allowed_str = " / ".join(sorted(f.value for f in supported))
        return (
            False,
            f"模型格式 {model_format.value} 与 {backend.value} 不兼容（{backend.value} 仅支持 {allowed_str}）。",
        )

    @staticmethod
    def apply_hardware_recommendation(
        cfg: InferenceLaunchConfig,
        card: RecommendationCard,
        *,
        profile: Optional["HardwareProfile"] = None,
        param_billions: float = 0.0,
    ) -> InferenceLaunchConfig:
        """启动前按模型能力 + 硬件推荐自动填入上下文/提示词/输出预算与 -ngl。

        -ngl 与硬件判定同源（compute_offload_plan → evaluate_model_fit）：
        全量优先、装不下按显存比例、手动值不覆盖。
        """
        caps: ModelCapabilities = detect_model_capabilities(cfg.model_path)
        # context_size 仍是默认 4096 时视为“未指定”，按模型能力自动取到硬件上限；
        # 若调用方明确设了其它值，则以它为准再取小。
        requested = 0 if int(cfg.context_size or 0) == 4096 else int(cfg.context_size or 0)
        budget = plan_context_budget(
            caps,
            hardware_context=int(getattr(card, "max_context", 0) or 0),
            requested_context=requested,
        )
        cfg.context_size = budget.context_size
        cfg.prompt_char_budget = budget.prompt_chars
        cfg.max_output_tokens = budget.max_tokens
        manual_from_args = "-ngl" in [str(a) for a in (cfg.extra_args or [])]
        manual_requested = cfg.manual_gpu_layers if cfg.manual_gpu_layers is not None else None
        if profile is not None and not manual_from_args:
            from .hardware import compute_offload_plan

            plan = compute_offload_plan(
                profile,
                model_path=cfg.model_path,
                param_billions=param_billions or _guess_param_billions(cfg.model_path),
                context_tokens=cfg.context_size,
                manual_ngl=manual_requested,
            )
            cfg.gpu_layers = int(plan["ngl"])
            cfg.offload_plan = plan
            device = str(getattr(card, "device_mode", "") or "")
            cfg.offload_backend = "CPU" if int(plan["ngl"]) == 0 else (device or "GPU")
        elif manual_requested is not None:
            cfg.gpu_layers = int(manual_requested)
            cfg.offload_backend = "CPU" if int(manual_requested) == 0 else "GPU"
        else:
            cfg.gpu_layers = card.offload_layers
            cfg.offload_backend = "CPU" if int(card.offload_layers) == 0 else "GPU"
        if not cfg.offload_backend:
            cfg.offload_backend = "CPU" if int(cfg.gpu_layers) == 0 else "GPU"
        return cfg

    def build_command(self, cfg: InferenceLaunchConfig) -> List[str]:
        exe = str(cfg.backend_executable)
        if cfg.backend == BackendType.LLAMA_CPP:
            cmd = [
                exe,
                "-m", str(cfg.model_path),
                "--host", cfg.host,
                "--port", str(cfg.port),
                "-c", str(cfg.context_size),
                "-ngl", str(cfg.gpu_layers),
                "-t", str(cfg.threads),
            ]
            if cfg.log_file:
                cmd.extend(["--log-file", str(cfg.log_file), "-lv", "5"])
            if cfg.api_key:
                cmd.extend(["--api-key", cfg.api_key])
            if cfg.mmproj_path is not None and Path(cfg.mmproj_path).is_file():
                cmd.extend(["--mmproj", str(cfg.mmproj_path)])
            cmd.extend(cfg.extra_args)
            return cmd
        if cfg.backend == BackendType.VLLM:
            return [
                exe, "serve", str(cfg.model_path),
                "--host", cfg.host,
                "--port", str(cfg.port),
                "--max-model-len", str(cfg.context_size),
                *cfg.extra_args,
            ]
        return [exe, "serve", *cfg.extra_args]

    def preflight_validate(self, cfg: InferenceLaunchConfig) -> List[str]:
        """启动前四步预检：后端存在性、模型存在性、格式兼容性、端口占用。"""
        errors: List[str] = []
        exe_text = str(cfg.backend_executable).strip()
        if cfg.backend == BackendType.CUSTOM and exe_text in ("", ".", ".."):
            errors.append("自定义推理后端未配置可执行文件；请到「系统与代理设置」填写路径，或切换回 llama.cpp。")
        elif not cfg.backend_executable.is_file():
            errors.append(f"未找到推理后端程序（需要可执行文件）：{cfg.backend_executable}")
        if not cfg.model_path.exists():
            errors.append(f"未找到模型文件：{cfg.model_path}")
        compat_ok, compat_msg = self.check_compatibility(cfg.backend, cfg.model_format)
        if not compat_ok:
            errors.append(compat_msg)
        if not cfg.auto_port and self.is_port_in_use(cfg.host, cfg.port):
            suggested = self.find_available_port(cfg.host, cfg.port + 1)
            errors.append(f"端口 {cfg.port} 已被占用，建议切换为端口 {suggested}。")
        return errors

    def get_openai_endpoint_info(self) -> Dict[str, str]:
        """2.6 API 服务：展示 OpenAI 兼容地址、端口与 API Key。"""
        if not self.active_config:
            return {}
        base = f"http://{self.active_config.host}:{self.active_config.port}/v1"
        return {
            "base_url": base,
            "chat_completions_url": f"{base}/chat/completions",
            "api_key": self.active_config.api_key,
            "curl_example": (
                f'curl {base}/chat/completions '
                f'-H "Authorization: Bearer {self.active_config.api_key}" '
                f'-H "Content-Type: application/json" '
                f'-d \'{{"model":"local","messages":[{{"role":"user","content":"你好"}}]}}\''
            ),
        }

    def start(self, cfg: InferenceLaunchConfig) -> List[str]:
        """拉起子进程并记录日志；如预检失败直接返回中文错误列表。"""
        if cfg.auto_port and self.is_port_in_use(cfg.host, cfg.port):
            try:
                new_port = self.find_available_port(cfg.host, cfg.port + 1)
            except RuntimeError as exc:
                self._append_log(LogLevel.ERROR, str(exc))
                return [str(exc)]
            self._append_log(
                LogLevel.WARN,
                f"端口 {cfg.port} 已被占用，自动改用空闲端口 {new_port}。",
            )
            cfg.port = new_port
        errors = self.preflight_validate(cfg)
        if errors:
            for e in errors:
                self._append_log(LogLevel.ERROR, e)
            return errors

        cmd = self.build_command(cfg)
        if cfg.log_file:
            try:
                Path(cfg.log_file).parent.mkdir(parents=True, exist_ok=True)
            except Exception:
                pass
        self._append_log(LogLevel.INFO, f"启动推理后端：{' '.join(cmd)}")
        # 不读取 PIPE：llama-server 日志较多，管道写满后会把推理进程阻塞住。
        # 日志请查看本地模型库页面/高级模式；这里直接丢弃标准输出即可。
        try:
            self._process = subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                text=True,
                **hidden_kwargs(),
            )
        except OSError as exc:
            message = f"启动推理后端失败：{exc}"
            self._append_log(LogLevel.ERROR, message)
            return [message]
        self.active_config = cfg
        return []

    def stop(self, timeout: float = 5.0) -> None:
        """优雅终止子进程，避免残留后台僵尸进程。"""
        if not self._process:
            return
        if self._process.poll() is None:
            self._process.terminate()
            try:
                self._process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                self._process.kill()
                self._process.wait(timeout=2.0)
        self._append_log(LogLevel.INFO, "推理后端已优雅停止。")
        self._process = None
        self.active_config = None

    def _append_log(self, level: LogLevel, message: str) -> None:
        self.logs.append(LogEntry(timestamp=time.time(), level=level, message=message))
