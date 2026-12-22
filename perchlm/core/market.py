"""PerchLM 模型市场目录与本地缓存管理（2.1 节）。"""

from __future__ import annotations

import concurrent.futures
import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote, urlencode
from urllib.request import ProxyHandler, Request, build_opener

from .config import DEFAULT_APP_HOME
from .downloader import DownloadMirror, ModelSource
from .hardware import HardwareProfile


@dataclass
class MarketModelItem:
    model_id: str
    name: str
    author: str
    base_model: str
    series: str
    param_size: str          # 1B / 3B / 7B / 13B / 34B / 70B
    param_b_num: float       # 用于排序与硬件估算
    quant_type: str          # Q4_K_M / Q5_K_M / AWQ / GPTQ
    model_format: str        # GGUF / GPTQ / AWQ
    task_type: str           # 文本对话 / 代码 / 多模态视觉
    size_gb: float
    license_name: str
    source: str              # modelscope / huggingface / custom
    download_url: str
    filename: str
    summary: str
    example_prompt: str
    recommended_use: str
    sha256: Optional[str] = None
    repo_id: str = ""
    downloads: int = 0
    # 主源失败时按顺序尝试的备用源（同一文件、同一 SHA256）
    fallbacks: List[DownloadMirror] = field(default_factory=list)
    # 视觉模型随主模型一起下载的投影文件（llama.cpp 的 --mmproj）。
    mmproj_url: str = ""
    mmproj_filename: str = ""
    mmproj_sha256: Optional[str] = None
    mmproj_size_gb: float = 0.0
    mmproj_fallbacks: List[DownloadMirror] = field(default_factory=list)

    def hardware_fit_status(
        self, profile: Optional[HardwareProfile], *, context_tokens: Optional[int] = None,
    ) -> tuple[str, str]:
        """与本机顶部/引擎共用同一判定：按总显存+总内存估算，不看空闲显存。"""
        if not profile:
            return ("待检测硬件", "#94A3B8")
        gpu = profile.get_primary_gpu()
        from perchlm.core.hardware import (
            DEFAULT_FIT_MEASUREMENTS, compute_offload_plan, evaluate_model_fit, safe_context_tokens,
        )

        total_vram = gpu.total_vram_gb if (gpu and gpu.is_dedicated) else 0.0
        ctx = int(context_tokens or safe_context_tokens(total_vram))
        weight = self.size_gb + (self.mmproj_size_gb if self.mmproj_url else 0.0)
        plan = compute_offload_plan(
            profile, weight_gb=weight, param_billions=float(self.param_b_num or 0.0),
            context_tokens=ctx,
        )
        measured = DEFAULT_FIT_MEASUREMENTS.lookup(
            filename=self.filename, context_tokens=ctx, backend="llama.cpp",
            profile=profile, model_path="", offload_layers=int(plan["ngl"]),
            total_layers=int(plan["total_layers"]),
        )
        fit = evaluate_model_fit(
            total_vram_gb=total_vram,
            total_ram_gb=profile.total_ram_gb,
            weight_gb=weight,
            param_billions=float(self.param_b_num or 0.0),
            context_tokens=ctx,
            measured=measured,
            architecture=str(getattr(self, "architecture", "") or ""),
        )
        return fit["label"], fit["color"]


BUILTIN_CATALOG: List[MarketModelItem] = [
    MarketModelItem(
        model_id="qwen2.5-1.5b-q4",
        name="Qwen2.5-1.5B-Instruct",
        author="Qwen",
        base_model="Qwen2.5",
        series="Qwen2.5",
        param_size="1B",
        param_b_num=1.5,
        quant_type="Q4_K_M",
        model_format="GGUF",
        task_type="文本对话",
        size_gb=1.12,
        license_name="Apache-2.0",
        source=ModelSource.MODELSCOPE.value,
        download_url="https://modelscope.cn/models/Qwen/Qwen2.5-1.5B-Instruct-GGUF/resolve/master/qwen2.5-1.5b-instruct-q4_k_m.gguf",
        filename="qwen2.5-1.5b-instruct-q4_k_m.gguf",
        summary="轻量高速中英双语指令模型，低显存与轻薄本均可流畅运行。",
        example_prompt="请用通俗的语言向初中生解释什么是 Transformer 注意力机制。",
        recommended_use="轻量日常问答、摘要整理、核显或 4GB 以下显存设备测试",
    ),
    MarketModelItem(
        model_id="qwen2.5-3b-q4",
        name="Qwen2.5-3B-Instruct",
        author="Qwen",
        base_model="Qwen2.5",
        series="Qwen2.5",
        param_size="3B",
        param_b_num=3.0,
        quant_type="Q4_K_M",
        model_format="GGUF",
        task_type="文本对话",
        size_gb=2.10,
        license_name="Apache-2.0",
        source=ModelSource.MODELSCOPE.value,
        download_url="https://modelscope.cn/models/Qwen/Qwen2.5-3B-Instruct-GGUF/resolve/master/qwen2.5-3b-instruct-q4_k_m.gguf",
        filename="qwen2.5-3b-instruct-q4_k_m.gguf",
        summary="3B 级别高性价比中文对话模型，4GB 显存即可高速生成。",
        example_prompt="帮我将以下周报要点润色成适合发给技术总监的简明汇报。",
        recommended_use="办公写作、翻译润色、4GB–6GB 显存主力轻量模型",
    ),
    MarketModelItem(
        model_id="qwen2.5-7b-q4",
        name="Qwen2.5-7B-Instruct",
        author="Qwen",
        base_model="Qwen2.5",
        series="Qwen2.5",
        param_size="7B",
        param_b_num=7.0,
        quant_type="Q4_K_M",
        model_format="GGUF",
        task_type="文本对话",
        size_gb=4.68,
        license_name="Apache-2.0",
        source=ModelSource.MODELSCOPE.value,
        download_url="https://modelscope.cn/models/bartowski/Qwen2.5-7B-Instruct-GGUF/resolve/master/Qwen2.5-7B-Instruct-Q4_K_M.gguf",
        filename="Qwen2.5-7B-Instruct-Q4_K_M.gguf",
        summary="通义千问 2.5 旗舰 7B 模型，中文理解、逻辑推理与指令遵循均衡出色。",
        example_prompt="对比 SQLite 与 DuckDB 在本地桌面端分析百万行日志时的优缺点。",
        recommended_use="6GB–12GB 显存主力对话、知识问答与多轮推理",
    ),
    MarketModelItem(
        model_id="qwen2.5-coder-7b-q4",
        name="Qwen2.5-Coder-7B-Instruct",
        author="Qwen",
        base_model="Qwen2.5-Coder",
        series="Qwen2.5",
        param_size="7B",
        param_b_num=7.0,
        quant_type="Q4_K_M",
        model_format="GGUF",
        task_type="代码",
        size_gb=4.68,
        license_name="Apache-2.0",
        source=ModelSource.MODELSCOPE.value,
        download_url="https://modelscope.cn/models/Qwen/Qwen2.5-Coder-7B-Instruct-GGUF/resolve/master/qwen2.5-coder-7b-instruct-q4_k_m.gguf",
        filename="qwen2.5-coder-7b-instruct-q4_k_m.gguf",
        summary="面向代码生成、代码审查与 Debug 优化的 7B 专项模型。",
        example_prompt="使用 Python asyncio 写一个支持并发限制与断点续传的文件下载器。",
        recommended_use="本地编程助手、单测生成、离线代码重构",
    ),
    MarketModelItem(
        model_id="deepseek-r1-7b-q4",
        name="DeepSeek-R1-Distill-Qwen-7B",
        author="DeepSeek",
        base_model="Qwen2.5-Math-7B",
        series="DeepSeek",
        param_size="7B",
        param_b_num=7.0,
        quant_type="Q4_K_M",
        model_format="GGUF",
        task_type="文本对话",
        size_gb=4.68,
        license_name="MIT",
        source=ModelSource.MODELSCOPE.value,
        download_url="https://modelscope.cn/models/unsloth/DeepSeek-R1-Distill-Qwen-7B-GGUF/resolve/master/DeepSeek-R1-Distill-Qwen-7B-Q4_K_M.gguf",
        filename="DeepSeek-R1-Distill-Qwen-7B-Q4_K_M.gguf",
        summary="具备显式思维链推理能力的 7B 蒸馏模型，数学与复杂逻辑表现突出。",
        example_prompt="甲乙两人从相距 36 千米的两地同时相向而行，请分步给出解析过程。",
        recommended_use="数学解题、复杂算法推演、深度逻辑分析",
    ),
    MarketModelItem(
        model_id="llama3.2-3b-q4",
        name="Llama-3.2-3B-Instruct",
        author="Meta",
        base_model="Llama-3.2",
        series="Llama",
        param_size="3B",
        param_b_num=3.0,
        quant_type="Q4_K_M",
        model_format="GGUF",
        task_type="文本对话",
        size_gb=2.02,
        license_name="Llama-3.2",
        source=ModelSource.MODELSCOPE.value,
        download_url="https://modelscope.cn/models/bartowski/Llama-3.2-3B-Instruct-GGUF/resolve/master/Llama-3.2-3B-Instruct-Q4_K_M.gguf",
        filename="Llama-3.2-3B-Instruct-Q4_K_M.gguf",
        summary="Meta 轻量级端侧指令模型，英文写作与摘要速度极快。",
        example_prompt="Summarize the key differences between REST and gRPC in 5 bullet points.",
        recommended_use="英文写作辅助、快速分类与端侧轻量应用",
    ),
    MarketModelItem(
        model_id="qwen2-vl-7b-q4",
        name="Qwen2-VL-7B-Instruct (多模态视觉)",
        author="Qwen",
        base_model="Qwen2-VL",
        series="Qwen2-VL",
        param_size="7B",
        param_b_num=7.0,
        quant_type="Q4_K_M",
        model_format="GGUF",
        task_type="多模态视觉",
        size_gb=4.95,
        license_name="Apache-2.0",
        source=ModelSource.HUGGINGFACE.value,
        download_url="https://hf-mirror.com/bartowski/Qwen2-VL-7B-Instruct-GGUF/resolve/main/Qwen2-VL-7B-Instruct-Q4_K_M.gguf",
        filename="Qwen2-VL-7B-Instruct-Q4_K_M.gguf",
        mmproj_url="https://hf-mirror.com/bartowski/Qwen2-VL-7B-Instruct-GGUF/resolve/main/mmproj-Qwen2-VL-7B-Instruct-f16.gguf",
        mmproj_filename="mmproj-Qwen2-VL-7B-Instruct-f16.gguf",
        mmproj_sha256="a8f920894800b821a31a76540f14fde9dc1671003721509fc256e285e055c25d",
        mmproj_size_gb=1.26,
        summary="支持任意分辨率图文理解与 OCR 表格提取的多模态视觉大模型（下载时会附带 mmproj 视觉投影）。",
        example_prompt="请提取这张截图中的报错原因，并给出两条排查建议。",
        recommended_use="截图排错、图表解析、文档 OCR 与视觉问答",
    ),
    MarketModelItem(
        model_id="qwen2.5-14b-q4",
        name="Qwen2.5-14B-Instruct",
        author="Qwen",
        base_model="Qwen2.5",
        series="Qwen2.5",
        param_size="13B",
        param_b_num=14.0,
        quant_type="Q4_K_M",
        model_format="GGUF",
        task_type="文本对话",
        size_gb=8.99,
        license_name="Apache-2.0",
        source=ModelSource.MODELSCOPE.value,
        download_url="https://modelscope.cn/models/bartowski/Qwen2.5-14B-Instruct-GGUF/resolve/master/Qwen2.5-14B-Instruct-Q4_K_M.gguf",
        filename="Qwen2.5-14B-Instruct-Q4_K_M.gguf",
        summary="14B 甜点级高性能模型，适合 12GB–16GB 显存设备作为主力。",
        example_prompt="请为中小型电商系统设计一套高可用的订单超时取消架构方案。",
        recommended_use="长文档分析、架构设计、复杂代码与高质量中文创作",
    ),
    MarketModelItem(
        model_id="qwen2.5-32b-q4",
        name="Qwen2.5-32B-Instruct",
        author="Qwen",
        base_model="Qwen2.5",
        series="Qwen2.5",
        param_size="34B",
        param_b_num=32.0,
        quant_type="Q4_K_M",
        model_format="GGUF",
        task_type="文本对话",
        size_gb=19.85,
        license_name="Apache-2.0",
        source=ModelSource.MODELSCOPE.value,
        download_url="https://modelscope.cn/models/bartowski/Qwen2.5-32B-Instruct-GGUF/resolve/master/Qwen2.5-32B-Instruct-Q4_K_M.gguf",
        filename="Qwen2.5-32B-Instruct-Q4_K_M.gguf",
        summary="32B 级高质量中文旗舰模型，推理与写作能力全面，需要 24GB 显存或大内存卸载。",
        example_prompt="请为中小型电商系统设计一套高可用的订单超时取消架构方案。",
        recommended_use="24GB+ 显存工作站、长文档分析、架构设计与复杂中文创作",
    ),
    MarketModelItem(
        model_id="llama3.1-70b-q4",
        name="Llama-3.1-70B-Instruct",
        author="Meta",
        base_model="Llama-3.1",
        series="Llama",
        param_size="70B",
        param_b_num=70.0,
        quant_type="Q4_K_M",
        model_format="GGUF",
        task_type="文本对话",
        size_gb=42.52,
        license_name="Llama-3.1",
        source=ModelSource.MODELSCOPE.value,
        download_url="https://modelscope.cn/models/bartowski/Meta-Llama-3.1-70B-Instruct-GGUF/resolve/master/Meta-Llama-3.1-70B-Instruct-Q4_K_M.gguf",
        filename="Meta-Llama-3.1-70B-Instruct-Q4_K_M.gguf",
        summary="70B 大参数旗舰级开源模型，需多卡或大显存工作站承载。",
        example_prompt="撰写一份完整的企业级私有大模型部署安全审计清单。",
        recommended_use="工作站级深度推理、复杂多文档综合分析",
    ),
]


HF_MIRROR_ENDPOINT = "https://hf-mirror.com"
HF_ENDPOINTS: Tuple[str, ...] = (HF_MIRROR_ENDPOINT, "https://huggingface.co")

def _hf_alternate_url(url: str) -> Optional[str]:
    """hf-mirror.com 与 huggingface.co 之间生成同一文件的备用直链。"""
    if not url:
        return None
    if url.startswith(HF_MIRROR_ENDPOINT + "/"):
        return url.replace(HF_MIRROR_ENDPOINT, "https://huggingface.co", 1)
    if url.startswith("https://huggingface.co/"):
        return url.replace("https://huggingface.co", HF_MIRROR_ENDPOINT, 1)
    return None


# 内置目录的 SHA256（来自 ModelScope API / Hugging Face LFS oid，2026-12 核对）
_BUILTIN_SHA256 = {
    "qwen2.5-1.5b-q4": "6a1a2eb6d15622bf3c96857206351ba97e1af16c30d7a74ee38970e434e9407e",
    "qwen2.5-3b-q4": "626b4a6678b86442240e33df819e00132d3ba7dddfe1cdc4fbb18e0a9615c62d",
    "qwen2.5-7b-q4": "65b8fcd92af6b4fefa935c625d1ac27ea29dcb6ee14589c55a8f115ceaaa1423",
    "qwen2.5-coder-7b-q4": "509287f78cb4d4cf6b3843734733b914b2c158e43e22a7f4bf5e963800894d3c",
    "deepseek-r1-7b-q4": "78272d8d32084548bd450394a560eb2d70de8232ab96a725769b1f9171235c1c",
    "llama3.2-3b-q4": "6c1a2b41161032677be168d354123594c0e6e67d2b9227c84f296ad037c728ff",
    "qwen2-vl-7b-q4": "30f199c2192fce1db0fbbbd484c7b2aa69ccce883890853f9807e1c837405a80",
    "qwen2.5-14b-q4": "e47ad95dad6ff848b431053b375adb5d39321290ea2c638682577dafca87c008",
    "qwen2.5-32b-q4": "2e5f6daea180dbc59f65a40641e94d3973b5dbaa32b3c0acf54647fa874e519e",
    "llama3.1-70b-q4": "f775c87029be95fb41df9e2882e6e938b73121c30ffc235ac6b6b880add49aa5",
}

# 魔搭主源的 Qwen/DeepSeek 官方仓库在 HF 镜像上也有同一文件；主源失败时回退到它
_MODELSCOPE_TO_HF_FALLBACK = {
    "qwen2.5-1.5b-q4": "https://hf-mirror.com/Qwen/Qwen2.5-1.5B-Instruct-GGUF/resolve/main/qwen2.5-1.5b-instruct-q4_k_m.gguf",
    "qwen2.5-3b-q4": "https://hf-mirror.com/Qwen/Qwen2.5-3B-Instruct-GGUF/resolve/main/qwen2.5-3b-instruct-q4_k_m.gguf",
    "qwen2.5-coder-7b-q4": "https://hf-mirror.com/Qwen/Qwen2.5-Coder-7B-Instruct-GGUF/resolve/main/qwen2.5-coder-7b-instruct-q4_k_m.gguf",
    "deepseek-r1-7b-q4": "https://hf-mirror.com/unsloth/DeepSeek-R1-Distill-Qwen-7B-GGUF/resolve/main/DeepSeek-R1-Distill-Qwen-7B-Q4_K_M.gguf",
    "qwen2.5-7b-q4": "https://hf-mirror.com/bartowski/Qwen2.5-7B-Instruct-GGUF/resolve/main/Qwen2.5-7B-Instruct-Q4_K_M.gguf",
    "llama3.2-3b-q4": "https://hf-mirror.com/bartowski/Llama-3.2-3B-Instruct-GGUF/resolve/main/Llama-3.2-3B-Instruct-Q4_K_M.gguf",
    "qwen2.5-14b-q4": "https://hf-mirror.com/bartowski/Qwen2.5-14B-Instruct-GGUF/resolve/main/Qwen2.5-14B-Instruct-Q4_K_M.gguf",
    "qwen2.5-32b-q4": "https://hf-mirror.com/bartowski/Qwen2.5-32B-Instruct-GGUF/resolve/main/Qwen2.5-32B-Instruct-Q4_K_M.gguf",
    "llama3.1-70b-q4": "https://hf-mirror.com/bartowski/Meta-Llama-3.1-70B-Instruct-GGUF/resolve/main/Meta-Llama-3.1-70B-Instruct-Q4_K_M.gguf",
}

for _item in BUILTIN_CATALOG:
    _item.sha256 = _item.sha256 or _BUILTIN_SHA256.get(_item.model_id)
    if _item.mmproj_url and not _item.mmproj_fallbacks:
        _mmproj_alt = _hf_alternate_url(_item.mmproj_url)
        if _mmproj_alt:
            _item.mmproj_fallbacks = [DownloadMirror(_mmproj_alt, ModelSource.HUGGINGFACE)]
    if _item.source == ModelSource.MODELSCOPE.value:
        _fallback_url = _MODELSCOPE_TO_HF_FALLBACK.get(_item.model_id)
        if _fallback_url:
            _item.fallbacks = [DownloadMirror(_fallback_url, ModelSource.HUGGINGFACE)]
    else:
        # 镜像/官方站互为备用（同一仓库同一文件，仍以 SHA256 校验）
        _fallback_url = _hf_alternate_url(_item.download_url)
        if _fallback_url:
            _item.fallbacks = [DownloadMirror(_fallback_url, ModelSource.HUGGINGFACE)]

# 单个模型仓库优先收录的量化文件（按此顺序挑选，最多 4 个）
_QUANT_PREFERENCE: Tuple[str, ...] = (
    "Q4_K_M",
    "Q5_K_M",
    "Q8_0",
    "Q6_K",
    "Q4_K_S",
    "Q3_K_M",
    "Q3_K_S",
    "Q2_K",
    "IQ4_XS",
    "IQ4_NL",
    "Q4_0",
    "Q5_0",
    "F16",
    "BF16",
)

# 这些任务类型不是聊天/推理模型，跳过（音频、向量、图像生成等）
_SKIP_PIPELINES = {
    "feature-extraction",
    "sentence-similarity",
    "text-ranking",
    "image-to-image",
    "text-to-image",
    "automatic-speech-recognition",
    "text-to-speech",
    "audio-classification",
    "text-classification",
    "token-classification",
    "zero-shot-classification",
    "image-segmentation",
    "object-detection",
}

_SKIP_NAME_KEYWORDS = ("embed", "rerank", "whisper", "vocoder", "stable-diffusion", "sdxl", "flux")
_AUX_FILE_KEYWORDS = ("mmproj", "mtp", "dflash", "draft", "imatrix", "lora", "adapter", "projector")

_SPLIT_FILE_RE = re.compile(r"-\d{5}-of-\d{5}\.gguf$", re.IGNORECASE)
_QUANT_RE = re.compile(r"(IQ\d_[A-Z0-9_]+|Q\d(?:_[A-Z0-9]+)+|Q\d_0|BF16|F16|F32)", re.IGNORECASE)
_PARAM_RE = re.compile(r"(?<![A-Za-z0-9])(\d+(?:\.\d+)?)\s*[Bb](?![A-Za-z0-9])")

_RETIRED_BUILTIN_IDS = {"qwen2.5-32b-awq", "llama3.1-70b-gptq"}


def _http_get_json(url: str, proxy: Optional[str], timeout: float) -> Any:
    handlers = ProxyHandler({"http": proxy, "https": proxy}) if proxy else ProxyHandler({})
    opener = build_opener(handlers)
    req = Request(
        url,
        headers={"User-Agent": "PerchLM/2.0", "Accept": "application/json"},
    )
    with opener.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _extract_quant(filename: str) -> str:
    m = _QUANT_RE.search(Path(filename).stem)
    return m.group(1).upper() if m else "GGUF"


def _param_bucket(param_b: float) -> str:
    if param_b <= 0:
        return "7B"
    if param_b < 2:
        return "1B"
    if param_b < 5:
        return "3B"
    if param_b < 10:
        return "7B"
    if param_b < 18:
        return "13B"
    if param_b < 45:
        return "34B"
    return "70B"


def _parse_param_b(text: str) -> float:
    m = _PARAM_RE.search(text)
    return float(m.group(1)) if m else 0.0


def _guess_task_type(repo_id: str) -> str:
    low = repo_id.lower()
    if any(k in low for k in ("-vl", "_vl", "vision", "llava", "multimodal", "internvl", "minicpm-v", "pixtral", "moondream")):
        return "多模态视觉"
    if any(k in low for k in ("coder", "code-", "code_", "codestral", "starcoder", "codeqwen")):
        return "代码"
    return "文本对话"


def _select_gguf_quants(
    files: List[Dict[str, Any]],
    name_param_b: float = 0.0,
    limit: int = 4,
) -> Tuple[List[Tuple[str, str, int, str]], float]:
    """从仓库文件树中选择可单独下载的完整 GGUF 模型文件。

    跳过 mmproj（视觉投影）、MTP/草稿模块、分卷文件（-00001-of-00004）与
    与参数量明显不符的残缺文件。返回 (选中文件列表, 推断出的参数量 B)。
    选中元素为 (量化等级, 文件路径, 字节大小, sha256)。
    """
    # 同一量化等级若存在多个文件，保留体积最大的那个（骨架/草稿文件通常很小）
    by_quant: Dict[str, Tuple[str, str, int, str, float]] = {}
    for f in files:
        path = str(f.get("path") or "")
        low = path.lower()
        if f.get("type") != "file" or not low.endswith(".gguf"):
            continue
        if any(k in low for k in _AUX_FILE_KEYWORDS) or _SPLIT_FILE_RE.search(low):
            continue
        size = int(f.get("size") or (f.get("lfs") or {}).get("size") or 0)
        if size <= 0:
            continue
        lfs = f.get("lfs") or {}
        sha = str(lfs.get("oid") or "")
        quant = _extract_quant(path)
        size_gb = size / (1024 ** 3)
        prev = by_quant.get(quant)
        if prev is None or size > prev[2]:
            by_quant[quant] = (quant, path, size, sha, size_gb)

    if not by_quant:
        return [], name_param_b

    if name_param_b > 0:
        filtered = {
            q: c
            for q, c in by_quant.items()
            if _file_size_looks_sane(name_param_b, q, c[4])
        }
        param_b = name_param_b
    else:
        # 名称里没有参数规模：用各文件大小反推，保留与最大估算值一致的量化
        estimates = {
            q: c[4] / (0.62 * _quant_size_scale(q)) for q, c in by_quant.items()
        }
        target = max(estimates.values()) if estimates else 0.0
        filtered = {
            q: c
            for q, c in by_quant.items()
            if target <= 0 or 0.45 * target <= estimates[q] <= 1.8 * target
        }
        param_b = target

    ordered: List[Tuple[str, str, int, str, float]] = []
    for q in _QUANT_PREFERENCE:
        if q in filtered:
            ordered.append(filtered.pop(q))
    # 非主流量化等级（如 Q4_K_XL）按体积从小到大补齐
    ordered.extend(sorted(filtered.values(), key=lambda x: x[2]))
    return [(q, p, s, h) for q, p, s, h, _ in ordered[:limit]], param_b


def _quant_size_scale(quant: str) -> float:
    q = quant.upper()
    if q.startswith(("F16", "BF16", "F32")):
        return 3.2
    if q.startswith(("Q2", "IQ2")):
        return 0.55
    if q.startswith(("Q3", "IQ3")):
        return 0.72
    if q.startswith(("Q5", "IQ5")):
        return 1.17
    if q.startswith(("Q6", "IQ6")):
        return 1.34
    if q.startswith(("Q8", "IQ8")):
        return 1.7
    return 1.0


def _file_size_looks_sane(param_b: float, quant: str, size_gb: float) -> bool:
    """过滤掉明显不是完整模型的文件（如几 MB 的假 GGUF、草稿模块等）。"""
    if param_b <= 0:
        return size_gb > 0
    expected = param_b * 0.62 * _quant_size_scale(quant)
    return expected * 0.35 <= size_gb <= expected * 2.5


def search_gguf_models(
    query: str = "",
    *,
    limit_repos: int = 24,
    timeout: float = 12.0,
    proxy: Optional[str] = None,
) -> Tuple[List[MarketModelItem], List[str]]:
    """联网搜索可被内置 llama.cpp 直接运行的 GGUF 模型。

    数据来自 Hugging Face（默认走 hf-mirror.com 国内镜像，失败时回退官方站）。
    搜索框留空时按下载量拉取热门 GGUF 模型。返回 (模型列表, 错误信息列表)。
    """
    errors: List[str] = []
    endpoint: Optional[str] = None
    repos: List[Dict[str, Any]] = []
    params: Dict[str, str] = {
        "filter": "gguf",
        "sort": "downloads",
        "direction": "-1",
        "limit": str(max(1, limit_repos)),
        "full": "true",
    }
    q = (query or "").strip()
    if q:
        params["search"] = q
    qs = urlencode(params)

    for ep in HF_ENDPOINTS:
        try:
            data = _http_get_json(f"{ep}/api/models?{qs}", proxy, timeout)
            if isinstance(data, list):
                endpoint = ep
                repos = data
                break
            errors.append(f"{ep} 返回了意外的数据格式")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{ep} 无法访问：{exc}")

    if not endpoint:
        return [], errors

    candidates: List[Dict[str, Any]] = []
    for repo in repos:
        if not isinstance(repo, dict):
            continue
        repo_id = str(repo.get("id") or repo.get("modelId") or "")
        if not repo_id or "/" not in repo_id:
            continue
        if repo.get("private") or repo.get("gated"):
            continue
        pipeline = str(repo.get("pipeline_tag") or "").lower()
        if pipeline in _SKIP_PIPELINES:
            continue
        low = repo_id.lower()
        if any(k in low for k in _SKIP_NAME_KEYWORDS):
            continue
        sibling_names = [
            str(s.get("rfilename") or "")
            for s in (repo.get("siblings") or [])
            if isinstance(s, dict)
        ]
        has_single_gguf = any(
            n.lower().endswith(".gguf") and "mmproj" not in n.lower() and not _SPLIT_FILE_RE.search(n)
            for n in sibling_names
        )
        if not has_single_gguf:
            continue
        candidates.append(repo)

    if not candidates:
        return [], errors

    tree_map: Dict[str, Any] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        futures = {
            pool.submit(
                _http_get_json,
                f"{endpoint}/api/models/{repo_id}/tree/main?recursive=true",
                proxy,
                timeout,
            ): repo_id
            for repo_id in (
                str(r.get("id") or r.get("modelId") or "") for r in candidates
            )
            if repo_id
        }
        for fut in concurrent.futures.as_completed(futures):
            rid = futures[fut]
            try:
                res = fut.result()
                if isinstance(res, list):
                    tree_map[rid] = res
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{rid}: {exc}")

    items: List[MarketModelItem] = []
    seen_urls: set[str] = set()
    for repo in candidates:
        repo_id = str(repo.get("id") or repo.get("modelId") or "")
        files = tree_map.get(repo_id) or []
        if not files:
            continue
        name, author, tags, downloads, likes, license_name = _repo_basic_meta(repo)
        selected, param_b = _select_gguf_quants(files, _parse_param_b(name))
        if not selected:
            continue
        task = _guess_task_type(repo_id)
        for quant, path, size, sha in selected:
            size_gb = round(size / (1024 ** 3), 2)
            filename = Path(path).name
            url = f"{endpoint}/{repo_id}/resolve/main/{quote(path)}"
            if url in seen_urls:
                continue
            seen_urls.add(url)
            # 搜索命中的仓库记录下“另一侧”的 HF 地址，主源失败时可自动回退
            alt_url = _hf_alternate_url(url)
            items.append(
                MarketModelItem(
                    model_id=f"hf-{repo_id.replace('/', '--').lower()}-{quant.lower()}",
                    name=name,
                    author=author,
                    base_model=name,
                    series=name.split("-")[0],
                    param_size=_param_bucket(param_b),
                    param_b_num=round(param_b, 2),
                    quant_type=quant,
                    model_format="GGUF",
                    task_type=task,
                    size_gb=size_gb,
                    license_name=license_name,
                    source=ModelSource.HUGGINGFACE.value,
                    download_url=url,
                    filename=filename,
                    summary=(
                        f"Hugging Face 社区 GGUF 模型（下载量 {downloads:,}，点赞 {likes}）；"
                        "内置 llama.cpp 可直接本地部署。"
                    ),
                    example_prompt="你好，请简单介绍一下你自己，并说明你擅长哪些任务。",
                    recommended_use=_recommended_use(param_b, task),
                    sha256=sha or None,
                    repo_id=repo_id,
                    downloads=downloads,
                    fallbacks=([DownloadMirror(alt_url, ModelSource.HUGGINGFACE)] if alt_url else []),
                )
            )

    items.sort(key=lambda it: (-it.downloads, it.param_b_num, it.name, it.quant_type))
    return items, errors


def _repo_basic_meta(repo: Dict[str, Any]) -> Tuple[str, str, List[str], int, int, str]:
    repo_id = str(repo.get("id") or repo.get("modelId") or "")
    name = repo_id.split("/")[-1]
    if name.upper().endswith("-GGUF"):
        name = name[:-5]
    author = repo_id.split("/")[0]
    tags = [str(t) for t in (repo.get("tags") or [])]
    license_name = next(
        (t.split(":", 1)[1] for t in tags if t.lower().startswith("license:")),
        "未知",
    )
    downloads = int(repo.get("downloads") or 0)
    likes = int(repo.get("likes") or 0)
    return name, author, tags, downloads, likes, license_name


def _recommended_use(param_b: float, task: str) -> str:
    if param_b <= 3.5:
        base = "低显存/核显轻量对话、摘要与翻译"
    elif param_b <= 9:
        base = "8GB 显存左右主力对话、写作与知识问答"
    elif param_b <= 16:
        base = "12GB–16GB 显存高质量推理与长文分析"
    elif param_b <= 45:
        base = "24GB 显存工作站级推理"
    else:
        base = "多卡或大内存工作站深度推理"
    if task == "代码":
        base += "、代码生成与审查"
    elif task == "多模态视觉":
        base += "、图文理解与截图问答"
    return base


class MarketCatalogManager:
    """本地缓存 + 可筛选的模型市场管理器。"""

    def __init__(self, cache_file: Optional[Path] = None) -> None:
        self.cache_file = cache_file or (DEFAULT_APP_HOME / "market_cache.json")
        self.items: List[MarketModelItem] = []
        self.load()

    def load(self) -> List[MarketModelItem]:
        builtin_by_id = {b.model_id: b for b in BUILTIN_CATALOG}
        if self.cache_file.exists():
            try:
                raw = json.loads(self.cache_file.read_text(encoding="utf-8"))
                items: List[MarketModelItem] = []
                for x in raw.get("items", []):
                    if not isinstance(x, dict):
                        continue
                    row = dict(x)
                    fallbacks: List[DownloadMirror] = []
                    for f in row.get("fallbacks") or []:
                        if isinstance(f, dict) and f.get("url"):
                            try:
                                src = ModelSource(str(f.get("source") or ModelSource.HUGGINGFACE.value))
                            except ValueError:
                                src = ModelSource.HUGGINGFACE
                            fallbacks.append(DownloadMirror(str(f["url"]), src))
                        elif isinstance(f, DownloadMirror):
                            fallbacks.append(f)
                    row["fallbacks"] = fallbacks
                    row["sha256"] = row.get("sha256") or None
                    try:
                        item = MarketModelItem(**row)
                    except Exception:
                        continue
                    if not item.fallbacks:
                        alt = _hf_alternate_url(item.download_url)
                        if alt and item.source == ModelSource.HUGGINGFACE.value:
                            item.fallbacks = [DownloadMirror(alt, ModelSource.HUGGINGFACE)]
                    items.append(item)
                # 内置模型始终用当前代码中的最新元数据（URL、SHA256、备用源）刷新；
                # 自定义/联网搜索结果保留。这样旧 market_cache.json 也会自动补齐校验信息。
                merged: List[MarketModelItem] = []
                seen: set[str] = set()
                for item in items:
                    if item.model_id in _RETIRED_BUILTIN_IDS:
                        continue
                    builtin = builtin_by_id.get(item.model_id)
                    if builtin is not None:
                        merged.append(builtin)
                        seen.add(item.model_id)
                    else:
                        merged.append(item)
                for builtin in BUILTIN_CATALOG:
                    if builtin.model_id not in seen:
                        merged.append(builtin)
                        seen.add(builtin.model_id)
                if merged:
                    self.items = merged
                    self.save()
                    return self.items
            except Exception:
                pass
        self.items = list(BUILTIN_CATALOG)
        self.save()
        return self.items

    def save(self) -> None:
        self.cache_file.parent.mkdir(parents=True, exist_ok=True)
        payload = {"version": 2, "items": [asdict(i) for i in self.items]}
        self.cache_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    def add_custom_item(self, item: MarketModelItem) -> None:
        self.items.insert(0, item)
        self.save()

    def merge_items(self, new_items: List[MarketModelItem]) -> Tuple[int, int]:
        """合并联网搜索结果，按 model_id 去重，返回 (新增数, 更新数)。"""
        index = {it.model_id: idx for idx, it in enumerate(self.items)}
        added = updated = 0
        for item in new_items:
            if item.model_id in index:
                self.items[index[item.model_id]] = item
                updated += 1
            else:
                index[item.model_id] = len(self.items)
                self.items.append(item)
                added += 1
        self.save()
        return added, updated

    def filter_items(
        self,
        *,
        keyword: str = "",
        source: str = "全部",
        model_format: str = "全部",
        param_size: str = "全部",
        task_type: str = "全部",
    ) -> List[MarketModelItem]:
        tokens = [t for t in keyword.strip().lower().split() if t]
        res: List[MarketModelItem] = []
        for it in self.items:
            if tokens:
                haystack = " ".join(
                    [
                        it.name,
                        it.author,
                        it.base_model,
                        it.series,
                        it.summary,
                        it.quant_type,
                        it.task_type,
                        it.model_format,
                        it.repo_id,
                    ]
                ).lower()
                if not all(tok in haystack for tok in tokens):
                    continue
            if source != "全部" and it.source != source:
                continue
            if model_format != "全部" and it.model_format != model_format:
                continue
            if param_size != "全部" and it.param_size != param_size:
                continue
            if task_type != "全部" and it.task_type != task_type:
                continue
            res.append(it)
        return res
