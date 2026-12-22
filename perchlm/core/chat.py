"""PerchLM 内置对话、多模态编码、场景提示词与双模型并排对比模块。

严格实现《PerchLM 开发总提示词》第 2.5、4.1、4.6 节规范：
- 流式 SSE 输出与随时中断生成
- 会话管理（新建、重命名、删除、清空上下文）与 Markdown / TXT 导出（含时间、系统提示词与参数快照）
- 多模态视觉模型图片 Base64 编码封装
- 内置场景提示词模板（代码助手、论文摘要、翻译、数据分析、文本润色、数学解题）
- 双模型并排对比：独立参数面板、并发双向流式生成、启动前硬件承载校验
"""

from __future__ import annotations

import asyncio
import base64
import datetime as dt
import mimetypes
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Dict, List, Optional, Tuple


LEGACY_GENERAL_PROMPT = "你是一个乐于助人的中文 AI 助手。请准确、简洁、自然地回答用户问题；不确定时如实说明，不要编造。"

BUILTIN_PROMPT_TEMPLATES: Dict[str, str] = {
    "通用助手": (
        "你是一个乐于助人的中文 AI 助手。请准确、自然地回答用户问题；"
        "如果用户明确要求写文章、论文、故事、代码或指定篇幅，请按要求完整输出；"
        "不确定时如实说明，不要编造。"
    ),
    "代码助手": "你是一名资深软件工程师。请直接给出可运行、结构清晰且带关键注释的代码，并指出潜在边界条件。",
    "论文摘要": "你是一名学术研究助理。请按“研究问题、核心方法、关键实验结论、局限性”四段结构提炼要点。",
    "翻译": "你是一名专业双语译者。请保持原文逻辑与专业术语准确，输出自然流畅的目标语言译文。",
    "数据分析": "你是一名数据分析师。请基于给定数据提取关键趋势、异常值与可执行业务建议，避免主观臆断。",
    "文本润色": "你是一名专业编辑。请在不改变原意的前提下优化表达流畅度、精简冗余词汇并提升逻辑连贯性。",
    "数学解题": "你是一名数学教师。请分步骤清晰推导，每步说明所用公式或定理，并在最后给出验算结果。",
}


@dataclass
class SamplingParams:
    temperature: float = 0.7
    top_p: float = 0.9
    top_k: int = 40
    max_tokens: int = 2048
    repeat_penalty: float = 1.1
    context_length: int = 4096


@dataclass
class ChatMessage:
    role: str  # "system" | "user" | "assistant"
    content: str
    image_paths: List[str] = field(default_factory=list)
    created_at: str = field(default_factory=lambda: dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    sources: List[Dict[str, str]] = field(default_factory=list)
    feedback: Dict[str, Any] = field(default_factory=dict)
    reasoning: str = ""
    reasoning_seconds: float = 0.0
    warning: str = ""
    # llama-server / OpenAI 兼容服务返回的推理统计：
    # cache_hit_tokens / prompt_tokens / generated_tokens / tokens_per_second
    metrics: Dict[str, Any] = field(default_factory=dict)


def extract_inference_metrics(
    chunk: Dict[str, Any],
    elapsed_seconds: float = 0.0,
) -> Dict[str, Any]:
    """从最后一条 SSE chunk 的 timings/usage 提取缓存命中和生成速度。

    llama-server 的 timings 里 prompt_n 是本次实际处理的 token 数，
    cache_n 是复用缓存、未重新计算的 prompt token 数；所以总 prompt 为
    cache_n + prompt_n，缓存命中率 = cache_n / (cache_n + prompt_n)。
    其他 OpenAI 兼容服务没有 timings 时退回 usage + 总耗时估算。
    """
    timings = chunk.get("timings") if isinstance(chunk, dict) else None
    usage = chunk.get("usage") if isinstance(chunk, dict) else None

    def as_int(value: Any) -> int:
        try:
            return max(0, int(float(value)))
        except Exception:
            return 0

    if isinstance(timings, dict):
        cache_n = as_int(timings.get("cache_n"))
        prompt_n = as_int(timings.get("prompt_n"))
        prompt_total = cache_n + prompt_n
        predicted_n = as_int(timings.get("predicted_n"))
        try:
            tps = max(0.0, float(timings.get("predicted_per_second") or 0.0))
        except Exception:
            tps = 0.0
        try:
            prompt_tps = max(0.0, float(timings.get("prompt_per_second") or 0.0))
        except Exception:
            prompt_tps = 0.0
        return {
            "cache_hit_tokens": cache_n,
            "prompt_tokens": prompt_total,
            "generated_tokens": predicted_n,
            "tokens_per_second": tps,
            "prompt_tokens_per_second": prompt_tps,
        }

    if isinstance(usage, dict):
        prompt_total = as_int(usage.get("prompt_tokens"))
        generated = as_int(usage.get("completion_tokens"))
        details = usage.get("prompt_tokens_details")
        cache_n = as_int(details.get("cached_tokens")) if isinstance(details, dict) else 0
        tps = generated / elapsed_seconds if elapsed_seconds > 0 and generated > 0 else 0.0
        return {
            "cache_hit_tokens": cache_n,
            "prompt_tokens": prompt_total,
            "generated_tokens": generated,
            "tokens_per_second": tps,
        }
    return {}


def format_inference_metrics(metrics: Dict[str, Any]) -> str:
    """把推理统计格式化成界面上的短文本。"""
    if not isinstance(metrics, dict) or not metrics:
        return ""
    parts: List[str] = []
    prompt = int(metrics.get("prompt_tokens") or 0)
    cache = int(metrics.get("cache_hit_tokens") or 0)
    if prompt > 0:
        ratio = cache * 100.0 / prompt
        parts.append(f"缓存命中 {ratio:.1f}%（{cache}/{prompt}）")
    try:
        tps = float(metrics.get("tokens_per_second") or 0.0)
    except Exception:
        tps = 0.0
    if tps > 0:
        parts.append(f"生成 {tps:.1f} tok/s")
    return " · ".join(parts)


def split_think_tags(text: str) -> Tuple[str, str]:
    """把模型输出中的 <think>…</think> 与正式回答分开。

    返回 (reasoning, answer)。未闭合的 <think> 视为思考中（后续输出仍归入 reasoning），
    兼容推理模型把思维链直接写进 content 的情况。
    """
    open_tag = "<think>"
    close_tag = "</think>"
    raw = text or ""
    reasoning_parts: List[str] = []
    answer_parts: List[str] = []
    pos = 0
    while True:
        start = raw.find(open_tag, pos)
        if start == -1:
            answer_parts.append(raw[pos:])
            break
        answer_parts.append(raw[pos:start])
        end = raw.find(close_tag, start + len(open_tag))
        if end == -1:
            reasoning_parts.append(raw[start + len(open_tag) :])
            break
        reasoning_parts.append(raw[start + len(open_tag) : end])
        pos = end + len(close_tag)
    return "".join(reasoning_parts), "".join(answer_parts)


@dataclass
class ChatSession:
    session_id: str
    title: str
    system_prompt: str = BUILTIN_PROMPT_TEMPLATES["通用助手"]
    params: SamplingParams = field(default_factory=SamplingParams)
    messages: List[ChatMessage] = field(default_factory=list)

    def clear_context(self) -> None:
        self.messages.clear()

    def build_openai_messages(self, is_vision_model: bool = False) -> List[Dict[str, Any]]:
        payload: List[Dict[str, Any]] = []
        if self.system_prompt:
            payload.append({"role": "system", "content": self.system_prompt})
        for m in self.messages:
            # 错误/中断可能留下空的 assistant 占位，不能送进下一轮上下文
            if m.role == "assistant" and not (m.content or "").strip():
                continue
            if is_vision_model and m.image_paths:
                content_parts: List[Dict[str, Any]] = [{"type": "text", "text": m.content}]
                for img in m.image_paths:
                    content_parts.append(encode_image_for_openai(Path(img)))
                payload.append({"role": m.role, "content": content_parts})
            else:
                payload.append({"role": m.role, "content": m.content})
        return payload

    def export_markdown(self) -> str:
        """2.5 导出 Markdown：含导出时间、系统提示词与参数快照。"""
        now_str = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        lines = [
            f"# {self.title}",
            "",
            f"- **导出时间**：{now_str}",
            f"- **系统提示词**：{self.system_prompt}",
            (
                f"- **参数快照**：temperature={self.params.temperature}, "
                f"top_p={self.params.top_p}, top_k={self.params.top_k}, "
                f"max_tokens={self.params.max_tokens}, repeat_penalty={self.params.repeat_penalty}, "
                f"context_length={self.params.context_length}"
            ),
            "",
        ]
        for msg in self.messages:
            role_label = "用户" if msg.role == "user" else "助手"
            lines.append(f"## {role_label} ({msg.created_at})")
            lines.append("")
            lines.append(msg.content)
            if msg.sources:
                lines.append("")
                lines.append("参考来源：")
                for i, src in enumerate(msg.sources, 1):
                    lines.append(f"{i}. [{src.get('title', '')}]({src.get('url', '')})")
            lines.append("")
        return "\n".join(lines)

    def export_txt(self) -> str:
        now_str = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        lines = [
            f"会话标题：{self.title}",
            f"导出时间：{now_str}",
            f"系统提示词：{self.system_prompt}",
            f"参数快照：T={self.params.temperature} top_p={self.params.top_p} max_tokens={self.params.max_tokens}",
            "=" * 48,
        ]
        for msg in self.messages:
            role_label = "用户" if msg.role == "user" else "助手"
            lines.append(f"[{msg.created_at}] {role_label}：\n{msg.content}\n")
            if msg.sources:
                lines.append("参考来源：")
                for i, src in enumerate(msg.sources, 1):
                    lines.append(f"{i}. {src.get('title', '')} - {src.get('url', '')}")
                lines.append("")
        return "\n".join(lines)


def encode_image_for_openai(image_path: Path) -> Dict[str, Any]:
    """2.5 多模态分支：将上传图片自动编码为 OpenAI Vision Base64 Data URL。"""
    mime, _ = mimetypes.guess_type(str(image_path))
    mime = mime or "image/png"
    b64 = base64.b64encode(image_path.read_bytes()).decode("ascii")
    return {
        "type": "image_url",
        "image_url": {"url": f"data:{mime};base64,{b64}"},
    }


class DualModelArenaController:
    """4.1 双模型并排对比控制器：支持同一问题双向独立流式生成与独立中断。"""

    def __init__(self) -> None:
        self._stop_left = asyncio.Event()
        self._stop_right = asyncio.Event()

    def stop_side(self, side: str) -> None:
        if side == "left":
            self._stop_left.set()
        elif side == "right":
            self._stop_right.set()

    async def run_parallel_comparison(
        self,
        stream_left: AsyncIterator[str],
        stream_right: AsyncIterator[str],
        on_left_token: Callable[[str], None],
        on_right_token: Callable[[str], None],
    ) -> tuple[str, str]:
        self._stop_left.clear()
        self._stop_right.clear()

        async def _consume(
            stream: AsyncIterator[str],
            stop_evt: asyncio.Event,
            cb: Callable[[str], None],
        ) -> str:
            chunks: List[str] = []
            async for tok in stream:
                if stop_evt.is_set():
                    break
                chunks.append(tok)
                cb(tok)
            return "".join(chunks)

        left_text, right_text = await asyncio.gather(
            _consume(stream_left, self._stop_left, on_left_token),
            _consume(stream_right, self._stop_right, on_right_token),
        )
        return left_text, right_text
