"""对话页默认视图的纯映射：模式选项、人话状态与运行摘要。

只做显示/选项组合映射，不改变执行与验收语义。
"""

from __future__ import annotations

import re
from typing import Any, Dict, List

MODE_LABELS = {
    "daily": "日常问答",
    "online": "联网查资料",
    "files": "生成文件",
    "custom": "自定义",
}
MODE_OPTIONS: Dict[str, Dict[str, Any]] = {
    "daily": {"web_search": False, "kb": False, "deep_think": False, "project": False, "auto_file": "", "collab": False},
    "online": {"web_search": True, "kb": False, "deep_think": False, "project": False, "auto_file": "", "collab": False},
    "files": {"web_search": True, "kb": False, "deep_think": False, "project": False, "auto_file": "auto", "collab": False},
}
STATUS_LABELS = {
    "completed": "已完成",
    "incomplete": "未完成",
    "error": "失败",
    "fallback": "未完成",
    "aborted": "已取消",
    "repeated_tool_call": "未完成",
    "max_steps": "未完成",
    "repaired": "未完成",
    "running": "进行中",
}
FAILED_STATUSES = {"incomplete", "error", "fallback", "aborted", "repeated_tool_call", "max_steps", "repaired"}


def options_for_mode(mode: str) -> Dict[str, Any]:
    return dict(MODE_OPTIONS.get(mode, {}))


def mode_from_options(options: Dict[str, Any]) -> str:
    for mode, expected in MODE_OPTIONS.items():
        if all(options.get(k) == v for k, v in expected.items()):
            return mode
    return "custom"


def display_status(raw: str) -> str:
    key = str(raw or "").strip().lower()
    return STATUS_LABELS.get(key, "进行中" if key in {"", "running"} else "未完成")


def is_failed_status(raw: str) -> bool:
    return str(raw or "").strip().lower() in FAILED_STATUSES


_RUN_MARKERS = ("🫧", "执行方式：", "长文固定阶段机", "长文工作流阶段", "最终回答（主模型）", "可用工具：")


def parse_collab_content(raw: str) -> Dict[str, Any]:
    """把旧日志式协作文本拆成默认视图用的人话摘要，保留 raw 供运行详情。"""
    text = str(raw or "")
    marker = "══════ 最终回答（主模型）══════"
    is_run = any(m in text for m in _RUN_MARKERS) or marker in text
    if marker in text:
        before, after = text.split(marker, 1)
        final = after.split("\n结束原因：", 1)[0].strip()
        match = re.search(r"\n结束原因：([A-Za-z_]+)", "\n" + after)
        status = match.group(1) if match else "completed"
    else:
        before, final, status = text, ("" if is_run else text), ("running" if is_run else "")
    steps: List[Dict[str, str]] = []
    if is_run:
        if "联网搜索" in before or "🔎" in before:
            steps.append({"icon": "✅", "label": "查资料"})
        if "长文固定阶段机" in before or "长文工作流阶段" in before or "最终回答（主模型）" in text:
            if "主模型 →" in before or "子模型提纲" in before or "通用助手 →" in before:
                failed_outline = "通用助手 → 主模型（失败" in before or "提纲失败" in before
                steps.append({"icon": "⚠", "label": "列提纲（已跳过）"} if failed_outline else {"icon": "✅", "label": "列提纲"})
            if final:
                steps.append({"icon": "✅", "label": "写正文"})
            elif status == "running":
                steps.append({"icon": "⏳", "label": "写正文"})
            if final and ("【已生成文件】" in final or "【已生成文件】" in text or "已生成文件" in final):
                steps.append({"icon": "✅", "label": "生成文件"})
        else:
            steps.append({"icon": "✅", "label": "理解任务"})
            if not any(s["label"] == "查资料" for s in steps):
                steps.append({"icon": "✅", "label": "处理中" if status == "running" else "处理"})
            steps.append({"icon": "⏳" if status == "running" else "✅", "label": "生成回复"})
    return {"is_run": bool(is_run), "final": final, "status": status or ("running" if is_run else ""), "steps": steps, "raw": text}
