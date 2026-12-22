"""模型能力表、上下文预算、端点健康检查与多后端适配（P1-1 / P1-5）。

- 从 GGUF 头部元数据（或文件名）读取上下文长度、架构、名称，得到统一的
  ``ModelCapabilities``；不再把所有模型都当 4096 token / 5200 字符。
- 按“模型上下文 / 硬件推荐 / 用户指定”三者取小，计算提示词字符预算与最大输出。
- 统一的端点适配：llama.cpp、通用 OpenAI-compatible、Ollama。
- 启动前/请求前健康检查：连接拒绝、HTTP 401/404/503、模型未加载都给出可读提示。
- 备用模型链：只使用本机已存在文件，不自动下载。
"""

from __future__ import annotations

import json
import struct
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

_DEFAULT_CONTEXT = 4096

# (名称关键字, 上下文长度, 默认最大输出)
_FAMILY_TABLE: Tuple[Tuple[str, int, int], ...] = (
    ("qwen3", 40960, 4096),
    ("qwen2.5", 32768, 4096),
    ("qwen2", 32768, 4096),
    ("deepseek-r1", 32768, 4096),
    ("deepseek", 16384, 4096),
    ("llama-3.1", 131072, 4096),
    ("llama-3", 8192, 2048),
    ("gemma-3", 8192, 2048),
    ("gemma-2", 8192, 2048),
    ("gemma", 8192, 1024),
    ("mixtral", 32768, 2048),
    ("mistral", 32768, 2048),
    ("phi-4", 16384, 2048),
    ("phi-3", 4096, 1024),
    ("minicpm", 8192, 1024),
    ("internlm", 8192, 1024),
    ("glm", 8192, 1024),
    ("llama", 4096, 1024),
)
_VISION_HINTS = (
    "qwen2-vl", "qwen2.5-vl", "qwen3-vl", "-vl", "_vl", "llava", "minicpm-v",
    "internvl", "pixtral", "moondream", "vision", "multimodal", "gemma-3",
)


@dataclass
class ModelCapabilities:
    model_name: str = ""
    family: str = ""
    context_length: int = _DEFAULT_CONTEXT
    max_output_tokens: int = 1024
    supports_tools: bool = True
    supports_json_schema: bool = True
    supports_vision: bool = False
    reasoning: bool = False
    source: str = "default"  # gguf / name / default

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    def brief(self) -> str:
        parts = [
            self.model_name or self.family or "未知模型",
            f"上下文 {self.context_length}",
        ]
        if self.supports_vision:
            parts.append("视觉")
        if self.reasoning:
            parts.append("推理模型")
        parts.append("工具" if self.supports_tools else "无工具")
        return " | ".join(parts)


@dataclass
class ContextBudget:
    context_size: int
    prompt_chars: int
    max_tokens: int
    reserved_tokens: int = 0
    reason: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------- GGUF 元数据

_GGUF_TYPES = {
    0: ("B", 1),   # uint8
    1: ("b", 1),   # int8
    2: ("H", 2),   # uint16
    3: ("h", 2),   # int16
    4: ("I", 4),   # uint32
    5: ("i", 4),   # int32
    6: ("f", 4),   # float32
    7: ("?", 1),   # bool
    8: ("str", 0),  # string
    9: ("arr", 0),  # array
    10: ("Q", 8),  # uint64
    11: ("q", 8),  # int64
    12: ("d", 8),  # float64
}


def _read_exact(fh: Any, size: int) -> bytes:
    data = fh.read(size)
    if len(data) != size:
        raise EOFError("GGUF metadata truncated")
    return data


def _read_value(fh: Any, vtype: int) -> Any:
    if vtype == 8:
        length = struct.unpack("<Q", _read_exact(fh, 8))[0]
        if length > 10_000_000:
            raise ValueError("GGUF string too large")
        return _read_exact(fh, length).decode("utf-8", errors="ignore")
    if vtype == 9:
        elem_type = struct.unpack("<I", _read_exact(fh, 4))[0]
        count = struct.unpack("<Q", _read_exact(fh, 8))[0]
        if count > 2_000_000:
            raise ValueError("GGUF array too large")
        # 数组内容不参与能力判断：跳过（字符串数组需逐个读长度）。
        if elem_type == 8:
            for _ in range(count):
                _read_value(fh, 8)
        elif elem_type in _GGUF_TYPES and _GGUF_TYPES[elem_type][1] > 0:
            fh.seek(_GGUF_TYPES[elem_type][1] * count, 1)
        else:
            for _ in range(count):
                _read_value(fh, elem_type)
        return None
    spec = _GGUF_TYPES.get(vtype)
    if not spec:
        raise ValueError(f"unknown GGUF value type {vtype}")
    fmt, size = spec
    return struct.unpack("<" + fmt, _read_exact(fh, size))[0]


def read_gguf_metadata(path: Path | str, *, max_keys: int = 4096) -> Dict[str, Any]:
    """读取 GGUF 头部 KV 元数据；不是 GGUF 或读取失败返回空 dict。"""
    file_path = Path(path)
    if not file_path.is_file():
        return {}
    meta: Dict[str, Any] = {}
    try:
        with file_path.open("rb") as fh:
            if _read_exact(fh, 4) != b"GGUF":
                return {}
            _version = struct.unpack("<I", _read_exact(fh, 4))[0]
            _tensor_count = struct.unpack("<Q", _read_exact(fh, 8))[0]
            kv_count = struct.unpack("<Q", _read_exact(fh, 8))[0]
            for _ in range(min(int(kv_count), int(max_keys))):
                key_len = struct.unpack("<Q", _read_exact(fh, 8))[0]
                if key_len > 1_000_000:
                    break
                key = _read_exact(fh, key_len).decode("utf-8", errors="ignore")
                vtype = struct.unpack("<I", _read_exact(fh, 4))[0]
                value = _read_value(fh, vtype)
                if isinstance(value, (str, int, float, bool)):
                    meta[key] = value
                    if key in ("general.architecture", "general.name") or key.endswith(
                        (".context_length", ".embedding_length", ".block_count")
                    ):
                        continue
    except Exception:
        return meta
    return meta


# ---------------------------------------------------------------- 能力识别


def guess_model_family(model_name: str) -> Tuple[str, int, int]:
    """按模型名猜家族与默认上下文；未命中返回 ("", 4096, 1024)。"""
    low = (model_name or "").lower()
    for key, context, max_out in _FAMILY_TABLE:
        if key in low:
            return key, context, max_out
    return "", _DEFAULT_CONTEXT, 1024


def detect_model_capabilities(
    model_path: Path | str = "",
    *,
    model_name: str = "",
    gguf_meta: Optional[Dict[str, Any]] = None,
    use_gguf: bool = True,
) -> ModelCapabilities:
    """合并 GGUF 元数据 / 文件名，得到模型能力。"""
    path = Path(model_path) if str(model_path or "").strip() else None
    name = model_name or (path.name if path is not None else "")
    meta: Dict[str, Any] = dict(gguf_meta or {})
    used_meta = bool(meta)
    if use_gguf and not meta and path is not None and path.suffix.lower() == ".gguf":
        if path.is_file():
            meta = read_gguf_metadata(path)
            used_meta = bool(meta)
    if meta:
        name = str(meta.get("general.name") or name)
        arch = str(meta.get("general.architecture") or "")
        ctx = 0
        for key in (
            f"{arch}.context_length",
            "general.context_length",
            "context_length",
            "llama.context_length",
        ):
            try:
                ctx = int(meta.get(key) or 0)
            except Exception:
                ctx = 0
            if ctx > 0:
                break
    family, ctx_default, max_out_default = guess_model_family(name)
    if family == "" and meta:
        family = str(meta.get("general.architecture") or "").lower()
    low = name.lower()
    context_length = 0
    if meta:
        for key in (
            f"{str(meta.get('general.architecture') or '')}.context_length",
            "general.context_length",
            "context_length",
            "llama.context_length",
        ):
            try:
                context_length = int(meta.get(key) or 0)
            except Exception:
                context_length = 0
            if context_length > 0:
                break
    if context_length <= 0:
        context_length = ctx_default
    max_out = min(max(128, max_out_default), max(128, context_length // 2))
    is_base = any(k in low for k in ("base", "embed", "rerank", "bge-", "e5-"))
    return ModelCapabilities(
        model_name=name,
        family=family,
        context_length=int(context_length),
        max_output_tokens=int(min(4096, max_out)),
        supports_tools=not is_base,
        supports_json_schema=True,
        supports_vision=any(hint in low for hint in _VISION_HINTS),
        reasoning=any(k in low for k in ("deepseek-r1", "r1-distill", "qwq", "reasoning", "thinking")),
        source="gguf" if used_meta else ("name" if family else "default"),
    )


def plan_context_budget(
    caps: ModelCapabilities,
    *,
    hardware_context: int = 0,
    requested_context: int = 0,
    min_context: int = 1024,
) -> ContextBudget:
    """按模型能力/硬件推荐/用户指定三者取小，算上下文、输出与提示词字符预算。"""
    limit = max(min_context, int(caps.context_length or _DEFAULT_CONTEXT))
    if int(hardware_context or 0) > 0:
        limit = min(limit, max(min_context, int(hardware_context)))
    if int(requested_context or 0) > 0:
        limit = min(limit, max(min_context, int(requested_context)))
    context = max(min_context, limit)
    reserved = max(256, min(int(caps.max_output_tokens or 1024), context // 4, 4096))
    available = max(512, context - reserved - 256)
    # 小上下文（如显存紧时 -c 2048）允许把提示词预算压到 1200 字符；
    # 旧的下限 2500 在 2048 上下文里仍然太大，会让 llama-server 直接 HTTP 400。
    prompt_chars = max(1200, min(12000, int(available * 1.8)))
    reason = (
        f"上下文 {context} tokens（模型 {caps.context_length}"
        + (f"，硬件推荐 {hardware_context}" if hardware_context else "")
        + (f"，指定 {requested_context}" if requested_context else "")
        + f"）→ 预留输出 {reserved} tokens，提示词预算约 {prompt_chars} 字符"
    )
    return ContextBudget(
        context_size=context,
        prompt_chars=prompt_chars,
        max_tokens=reserved,
        reserved_tokens=reserved,
        reason=reason,
    )


def resolve_agent_budget(
    caps: ModelCapabilities,
    *,
    runtime_context_size: int = 0,
    runtime_prompt_budget: int = 0,
    runtime_max_output_tokens: int = 0,
) -> ContextBudget:
    """对话页/扩展页算智能体预算时，同时考虑模型库**实际启动**的上下文。

    模型文件标称 32768，但因显存/端口原因实际用 `-c 2048` 启动时，如果仍按标称
    算会给出 ~12000 字符的提示词 → llama-server HTTP 400 → 工具循环 error → fallback。
    这里以实际运行时的 context / prompt / max_output 上限再取小。
    """
    ctx = int(runtime_context_size or 0)
    budget = plan_context_budget(caps, requested_context=max(1024, ctx) if ctx > 0 else 0)
    if int(runtime_prompt_budget or 0) > 0:
        budget.prompt_chars = min(int(budget.prompt_chars), int(runtime_prompt_budget))
    if int(runtime_max_output_tokens or 0) > 0:
        budget.max_tokens = min(int(budget.max_tokens), int(runtime_max_output_tokens))
        budget.reserved_tokens = budget.max_tokens
    return budget


# ---------------------------------------------------------------- 端点健康检查


def _endpoint_parts(endpoint_url: str) -> Tuple[str, str]:
    """返回 (根地址, OpenAI base 地址)。输入可能是 .../v1 或 .../v1/chat/completions。"""
    base = (endpoint_url or "").strip().rstrip("/")
    if base.endswith("/chat/completions"):
        base = base[: -len("/chat/completions")]
    parts = urlsplit(base)
    root = f"{parts.scheme}://{parts.netloc}" if parts.scheme and parts.netloc else base
    return root, base


def check_endpoint_health(
    endpoint_url: str,
    *,
    api_key: str = "",
    model: str = "",
    timeout: float = 2.0,
) -> Tuple[bool, str]:
    """请求前检查端点是否可达、模型是否已加载。绝不抛异常，返回可读中文。"""
    root, base = _endpoint_parts(endpoint_url)
    if not root.startswith(("http://", "https://")):
        return False, f"接口地址无效：{endpoint_url!r}（应以 http:// 或 https:// 开头）"
    headers: Dict[str, str] = {}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    candidates = [root + "/health", base + "/models", root + "/v1/models"]
    seen: set = set()
    errors: List[str] = []
    reachable = False
    for url in candidates:
        if url in seen:
            continue
        seen.add(url)
        try:
            req = Request(url, headers=headers, method="GET")
            with urlopen(req, timeout=max(0.2, float(timeout))) as resp:
                status = int(getattr(resp, "status", 200) or 200)
                raw = resp.read(200_000).decode("utf-8", errors="ignore")
            if status == 200:
                try:
                    data = json.loads(raw)
                except Exception:
                    return True, f"模型服务可达（{root}/health 返回 200）"
                if isinstance(data, dict):
                    status_text = str(data.get("status") or "").lower()
                    if status_text in ("loading model", "loading"):
                        return False, "模型正在加载（llama-server /health 返回 loading model），请稍候再试。"
                    models = data.get("data") or data.get("models") or []
                    names = []
                    if isinstance(models, list):
                        for item in models:
                            if isinstance(item, dict):
                                names.append(str(item.get("id") or item.get("name") or ""))
                            elif isinstance(item, str):
                                names.append(item)
                    names = [n for n in names if n]
                    if names and model:
                        core = str(model).lower().replace(".gguf", "")
                        if any(core in n.lower() or n.lower() in core for n in names):
                            return True, f"模型服务健康，已加载目标模型（{len(names)} 个模型）"
                        return True, f"模型服务可达，但模型列表里没有 {model}（现有：{'、'.join(names[:3])}）"
                    if names:
                        return True, f"模型服务健康（{len(names)} 个模型）"
                    return True, "模型服务健康"
        except HTTPError as exc:
            if exc.code in (404, 405):
                continue  # 该路径不存在，换下一个
            if exc.code == 401:
                return False, "模型接口鉴权失败（HTTP 401）：请检查 API Key / 接口是否匹配。"
            if exc.code == 503:
                return False, "模型服务正在加载或暂不可用（HTTP 503），请稍候再试。"
            # 任何其它 HTTP 状态都说明“服务器在、接口路径可能不同”，不是连接失败。
            reachable = True
            errors.append(f"{url} → HTTP {exc.code}")
        except (URLError, TimeoutError, ConnectionError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            errors.append(f"{url} → {reason}")
    if reachable:
        return True, "模型服务可达（该服务未提供 /health 或 /models 接口，无法确认模型是否已加载）"
    detail = "；".join(errors[:2]) if errors else "接口无响应"
    return False, (
        f"无法连接模型服务（{detail}）。请确认已在「本地模型库」启动模型，"
        "且右上角接口地址、端口与推理服务一致。"
    )


# ---------------------------------------------------------------- 适配器


class EndpointAdapter:
    """通用 OpenAI-compatible 端点适配器。"""

    kind = "openai-compatible"

    def __init__(self, base_url: str, api_key: str = "", *, timeout: float = 2.0) -> None:
        self.base_url = (base_url or "").strip().rstrip("/")
        self.api_key = api_key
        self.timeout = timeout

    @property
    def chat_url(self) -> str:
        if self.base_url.endswith("/chat/completions"):
            return self.base_url
        return self.base_url + "/chat/completions"

    def health(self, model: str = "") -> Tuple[bool, str]:
        return check_endpoint_health(self.base_url, api_key=self.api_key, model=model, timeout=self.timeout)

    def list_models(self) -> List[str]:
        names: List[str] = []
        for url in (self.base_url + "/models", self.base_url + "/v1/models"):
            try:
                headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
                req = Request(url, headers=headers, method="GET")
                with urlopen(req, timeout=self.timeout) as resp:
                    data = json.loads(resp.read(500_000).decode("utf-8", errors="ignore"))
                for item in data.get("data") or []:
                    if isinstance(item, dict) and item.get("id"):
                        names.append(str(item["id"]))
                if names:
                    return names
            except Exception:
                continue
        return names


class LlamaCppAdapter(EndpointAdapter):
    kind = "llama.cpp"


class OllamaAdapter:
    """Ollama 本地服务适配：/api/tags 列模型，/api/show 查能力，/v1 走 OpenAI 兼容。"""

    kind = "ollama"

    def __init__(self, base_url: str = "http://127.0.0.1:11434", api_key: str = "", *, timeout: float = 2.0) -> None:
        base = (base_url or "http://127.0.0.1:11434").strip().rstrip("/")
        if base.endswith("/v1"):
            base = base[: -len("/v1")]
        self.base_url = base
        self.api_key = api_key
        self.timeout = timeout

    @property
    def chat_url(self) -> str:
        return self.base_url + "/v1/chat/completions"

    def health(self, model: str = "") -> Tuple[bool, str]:
        try:
            req = Request(self.base_url + "/api/tags", method="GET")
            with urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read(500_000).decode("utf-8", errors="ignore"))
            models = data.get("models") or []
            names = [str(m.get("name") or "") for m in models if isinstance(m, dict) and m.get("name")]
            if model and names and not any(str(model).lower() in n.lower() for n in names):
                return True, f"Ollama 服务可达，但没有模型 {model}（现有：{'、'.join(names[:3])}）"
            return True, f"Ollama 服务健康（{len(names)} 个模型）"
        except Exception as exc:  # noqa: BLE001
            return False, f"无法连接 Ollama（{self.base_url}）：{exc}"

    def list_models(self) -> List[str]:
        try:
            req = Request(self.base_url + "/api/tags", method="GET")
            with urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read(500_000).decode("utf-8", errors="ignore"))
            return [
                str(m.get("name") or "")
                for m in data.get("models") or []
                if isinstance(m, dict) and m.get("name")
            ]
        except Exception:
            return []

    def show_model(self, name: str) -> ModelCapabilities:
        """读取 Ollama /api/show 的上下文长度与能力。"""
        info: Dict[str, Any] = {}
        caps_list: List[str] = []
        try:
            payload = json.dumps({"name": name}).encode("utf-8")
            req = Request(
                self.base_url + "/api/show",
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urlopen(req, timeout=self.timeout) as resp:
                info = json.loads(resp.read(1_000_000).decode("utf-8", errors="ignore"))
            caps_list = [str(c) for c in info.get("capabilities") or []]
        except Exception:
            info = {}
        model_info = info.get("model_info") or {}
        ctx = 0
        for key, value in model_info.items():
            if str(key).endswith(".context_length"):
                try:
                    ctx = int(value)
                except Exception:
                    ctx = 0
                break
        caps = detect_model_capabilities(model_name=name, use_gguf=False)
        if ctx > 0:
            caps.context_length = ctx
        if caps_list:
            caps.supports_tools = "tools" in caps_list
            caps.supports_vision = "vision" in caps_list
            caps.reasoning = "thinking" in caps_list
        caps.source = "ollama"
        return caps


def make_endpoint_adapter(kind: str, base_url: str, api_key: str = "", *, timeout: float = 2.0) -> Any:
    """按后端类型返回适配器；未知类型按 OpenAI-compatible 处理。"""
    value = (kind or "").strip().lower()
    if value in ("ollama",):
        return OllamaAdapter(base_url or "http://127.0.0.1:11434", api_key, timeout=timeout)
    if value in ("llama.cpp", "llamacpp", "llama_cpp"):
        return LlamaCppAdapter(base_url, api_key, timeout=timeout)
    return EndpointAdapter(base_url, api_key, timeout=timeout)


# ---------------------------------------------------------------- 备用模型


def build_fallback_chain(
    primary: Path | str,
    candidates: Iterable[Path | str],
    *,
    max_fallback: int = 2,
) -> List[str]:
    """从备用候选里挑出本机真实存在的模型文件（绝不自动下载/联网）。

    排除主模型自身与重复项；只接受常见权重后缀；按顺序最多 max_fallback 个。
    """
    chain: List[str] = []
    seen: set = set()
    try:
        seen.add(str(Path(primary).resolve()).lower())
    except Exception:
        pass
    allowed = {".gguf", ".safetensors", ".bin", ".ggml"}
    for raw in candidates or []:
        text = str(raw or "").strip().strip('"')
        if not text:
            continue
        path = Path(text).expanduser()
        try:
            if not path.is_file():
                continue
            if path.suffix.lower() not in allowed:
                continue
            key = str(path.resolve()).lower()
        except Exception:
            continue
        if key in seen:
            continue
        seen.add(key)
        chain.append(str(path))
        if len(chain) >= max(0, int(max_fallback)):
            break
    return chain
