"""长文阶段机编排入口（从 Qt 页面搬到 core，页面只做适配）。

内部复用既有 LongformWorkflow 阶段机，不重写其内部逻辑；
本模块仅负责把 Qt 依赖替换为窄回调接口，便于 core 下直接单测。
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

from extensions.agent.loop import AgentRunResult
from perchlm.core.response_contract import (
    LongformWorkflow,
    extract_deliverable_text,
    looks_like_invalid_final,
    visible_char_count,
)
from perchlm.core.conversation_state import RequestScope, build_request_scope


@dataclass
class LongformCallbacks:
    current_request: str
    presearch: Dict[str, Any] = field(default_factory=dict)
    scope: Optional[RequestScope] = None
    has_simple_agent: bool = False
    simple_role: str = "researcher"
    workspace_dir: str = ""
    cancel_event: Optional[threading.Event] = None
    plain_answer: Callable[..., str] = lambda _p, **_kw: ""
    delegate: Callable[[Dict[str, Any]], Dict[str, Any]] = lambda _a: {"ok": False}
    emit_notice: Callable[[Dict[str, Any]], None] = lambda _e: None
    save_to_workspace: Callable[[str, RequestScope], Path] = lambda _c, _s: Path("")
    looks_like_bad_final: Callable[[str], bool] = looks_like_invalid_final


def run_longform_workflow(cb: LongformCallbacks) -> AgentRunResult:
    """core 下的长文固定阶段机编排，不依赖 Qt。"""
    scope = cb.scope or build_request_scope(cb.current_request, [])
    min_chars = int(scope.min_chars or 0)
    source_context = str(cb.presearch.get("context") or "")
    simple_role = cb.simple_role or "researcher"
    outline_fn = None
    self_check_fn = None
    cancelled = lambda: bool(cb.cancel_event is not None and cb.cancel_event.is_set())

    if cb.has_simple_agent:
        if simple_role == "reviewer":
            def self_check_fn(draft: str):
                if cancelled():
                    return False, "已取消"
                result = cb.delegate({
                    "agent_id": simple_role,
                    "task": (
                        "请复核以下最终稿是否对应用户请求、是否包含无依据结论或遗漏；"
                        "只返回简短复核意见，不要重写全文。\n"
                        f"用户请求：{cb.current_request[:1400]}\n\n草稿：{draft[:1800]}"
                    ),
                })
                if not result.get("ok"):
                    return False, "复核子模型失败：" + str(result.get("error") or "未知错误")
                return True, str(result.get("result") or "复核通过")
        elif simple_role == "researcher" or (simple_role == "assistant" and min_chars >= 1200):
            def outline_fn(_request_text: str) -> str:
                if cancelled():
                    return ""
                result = cb.delegate({
                    "agent_id": simple_role,
                    "task": (
                        "只根据本轮请求与已有检索资料，列出 3–6 条写作提纲或关键资料摘要；"
                        "不要写完整文章，不要编造资料中没有的事实。\n"
                        f"本轮请求：{cb.current_request[:1500]}"
                    ),
                })
                if not result.get("ok"):
                    raise RuntimeError(str(result.get("error") or "子模型提纲失败"))
                return str(result.get("result") or "")
        else:
            # 默认“通用助手”不是长文提纲的必需角色：短报告/未指定篇幅时
            # 直接让主模型依据检索资料写作，避免为了“协作”而强跑一次
            # 小模型调用（真机曾出现子模型 HTTP 400，但主模型报告本来就很好）。
            cb.emit_notice({
                "type": "notice",
                "text": "通用助手不参与本轮长文提纲（非必需步骤已跳过）；主模型直接依据资料写作。",
            })

    def writer_fn(prompt: str, attempt: int) -> str:
        if cancelled():
            raise RuntimeError("用户已中止长文工作流")
        raw = cb.plain_answer(
            prompt, timeout=180.0, max_tokens=2560 if min_chars else 1400,
        )
        text = extract_deliverable_text(raw)
        if not text or cb.looks_like_bad_final(text):
            raise RuntimeError(f"主模型第 {attempt + 1} 次未返回有效正文")
        if min_chars:
            for _ in range(2):
                if cancelled():
                    raise RuntimeError("用户已中止长文续写")
                visible = visible_char_count(text)
                if visible >= min_chars:
                    break
                remaining = min_chars - visible
                part_raw = cb.plain_answer(
                    "请紧接着续写下面的文章，保持同一主题与观点，不要重复开头或重新开始。\n"
                    f"当前约 {visible} 字，至少还需要 {remaining} 字。\n"
                    f"本轮要求：{cb.current_request[:700]}\n\n"
                    f"已写内容最后部分：\n{text[-900:]}\n\n请从断开处继续写正文。",
                    timeout=150.0, max_tokens=min(1536, max(512, remaining + 100)),
                )
                part = extract_deliverable_text(part_raw)
                if not part or cb.looks_like_bad_final(part) or part in text:
                    break
                text = text.rstrip() + "\n\n" + part.strip()
        return text

    cb.emit_notice({
        "type": "notice",
        "text": "检测到长文/报告/PPT 请求：使用固定阶段机（需求→资料→提纲→主模型写作→校验→交付），不进入自由工具循环。",
    })
    workflow = LongformWorkflow(max_retries=1, cancel_event=cb.cancel_event)
    wf_result = workflow.run(
        cb.current_request,
        sources_context=source_context,
        outline_fn=outline_fn,
        writer_fn=writer_fn,
        self_check_fn=self_check_fn,
        scope=scope,
        forbidden_topics=scope.forbidden_topics,
    )
    stage_summary = "；".join(
        f"{stage.name}={'OK' if stage.ok else 'FAIL'}({stage.attempts})"
        for stage in wf_result.stages
    )
    cb.emit_notice({"type": "notice", "text": f"长文工作流阶段：{stage_summary}"})
    if cancelled() or wf_result.status == "aborted":
        return AgentRunResult(final_answer="已根据用户指令中止长文任务，未生成文件。", stopped_reason="aborted")
    if not wf_result.ok:
        detail = "；".join(wf_result.issues) or wf_result.status
        return AgentRunResult(final_answer="长文工作流未通过验收：" + detail, stopped_reason="error")
    final_answer = wf_result.content
    if cb.workspace_dir:
        try:
            saved_path = cb.save_to_workspace(final_answer, scope)
        except Exception as exc:  # noqa: BLE001
            note = f"【工作区文件保存失败：{exc}】"
            final_answer += "\n\n" + note
            cb.emit_notice({"type": "notice", "text": note})
        else:
            final_answer += f"\n\n【已生成文件】{saved_path}"
            cb.emit_notice({"type": "notice", "text": f"长文已保存到工作区：{saved_path}"})
    return AgentRunResult(final_answer=final_answer, stopped_reason="completed")
