"""聊天页消息渲染 mixin：用户/助手消息块、人话步骤、结果卡片与折叠详情。

纯视图层，从 chat_page.py 拆出；状态、网络和会话保存仍在 ChatPage。

配色一律走 UI Kit token（`perchlm.ui.theme.T`），HTML 里不再写死 hex；
交互结果（过程步骤 / 生成文件 / 失败重试）用 Kit 组件做真实控件，信号统一
转成既有锚点 URL 交给 `ChatPage._on_chat_anchor_clicked`，不复制业务逻辑。
"""

from __future__ import annotations

import html
import re
from datetime import datetime
from pathlib import Path
from typing import Any, List
from urllib.parse import urlparse

from perchlm.core.chat import format_inference_metrics
from perchlm.core.chat_modes import (
    STATUS_LABELS,
    display_status,
    is_failed_status,
    parse_collab_content,
)
from perchlm.ui.pages import markdown_lite
from perchlm.ui.theme import T as _T

# Kit token 化的消息区配色（不再在 HTML 里写死 hex）
_C_ACCENT = _T.accent
_C_TEXT = _T.text
_C_MUTED = _T.text2
_C_FAINT = _T.text3
_C_WARN = _T.warn
_C_DANGER = _T.danger
_C_PANEL = _T.panel
_C_RAISED = _T.raised
_C_BORDER = _T.border
_C_BORDER_SOFT = _T.border_soft

#: 失败判定关键词（与历史口径一致）
_FAILURE_WORDS = ("未完成", "失败", "未通过", "没有正常完成", "未正常完成", "未生成文件")

#: 生成文件的类型友好名
_FILE_TYPE_NAMES = {
    ".docx": "Word 文档",
    ".pptx": "PPT 演示",
    ".md": "Markdown",
    ".txt": "文本",
    ".py": "Python",
    ".json": "JSON",
}

#: 用户界面绝不显示的内部信息：结束原因、暂存/工作区路径、绝对路径
_STATUS_LINE = re.compile(r"^\s*(结束原因|结束状态|退出码|exit code)\s*[:：].*$", re.MULTILINE)
_STAGING_LINE = re.compile(r"^\s*(暂存路径|暂存目录|临时目录|工作区|workspace)\s*[:：].*$", re.MULTILINE)
_ABS_PATH = re.compile(r"[A-Za-z]:\\[^\s\"'<>|，。；]+")


def sanitize_visible_text(text: str) -> str:
    """去掉英文状态码/内部路径，只留人话；完整运行日志仍进「运行详情」。"""
    out = _STATUS_LINE.sub("", str(text or ""))
    out = _STAGING_LINE.sub("", out)
    out = _ABS_PATH.sub(lambda m: Path(m.group(0)).name or "文件", out)
    return re.sub(r"\n{3,}", "\n\n", out).strip()


_STATUS_WORDS = re.compile(
    r"\b(completed|incomplete|error|fallback|aborted|max_steps|repeated_tool_call|repaired|running)\b"
)


def render_run_details_html(raw: str) -> str:
    """可见的运行详情：路径→文件名、英文状态→人话、Markdown 正常渲染。

    原始日志不进可见区（只留在「复制运行详情」的剪贴板内容里）。
    """
    return markdown_lite.to_html(humanize_visible_text(raw))


def humanize_visible_text(text: str) -> str:
    """可见区人话化（高级/简洁一致）：路径→文件名，英文状态词→中文标签。"""
    cleaned = sanitize_visible_text(str(text or ""))
    return _STATUS_WORDS.sub(lambda m: STATUS_LABELS.get(m.group(1), m.group(1)), cleaned)


def generated_file_paths(content: str) -> List[str]:
    paths: List[str] = []
    for raw in re.findall(r"【已生成文件】\s*([^\r\n]+)", str(content or "")):
        value = raw.strip()
        if value and value not in paths:
            paths.append(value)
    return paths


def generated_file_path(content: str) -> str:
    """从阶段机/工作区最终回答中取最后一个【已生成文件】路径。"""
    matches = generated_file_paths(content)
    return matches[-1] if matches else ""


def attach_committed_files(final_answer: str, committed: "list[str]") -> str:
    """把本轮已提交到工作区的真实产物路径写入最终回答的【已生成文件】标记。

    自由工具循环的提交产物只记录在运行清单里；长文阶段机的标记是暂存路径。
    这里按文件名把暂存标记换成正式路径，并补齐缺失标记。只改显示的文本，
    是否提交由后端验收决定（调用方只在 completed 时调用）。
    """
    text = str(final_answer or "")
    files = [str(p) for p in (committed or []) if str(p).strip()]
    if not files:
        return text
    by_name = {Path(p).name: p for p in files}

    def _fix_marker(match):
        raw_path = match.group(1).strip()
        return "【已生成文件】" + by_name.get(Path(raw_path).name, raw_path)

    text = re.sub(r"【已生成文件】\s*([^\r\n]+)", _fix_marker, text)
    present = {Path(p).name for p in generated_file_paths(text)}
    extra = [p for p in files if Path(p).name not in present]
    if extra:
        text += "\n\n" + "\n".join(f"【已生成文件】{p}" for p in extra)
    return text


def _human_size(size: int) -> str:
    if size >= 1024 * 1024:
        return f"{size / (1024 * 1024):.1f} MB"
    if size >= 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size} B"


def generated_file_meta(path: Path) -> str:
    """生成文件的一句话元信息：类型 · 大小 · 时间（不存在时说明已移动）。"""
    type_name = _FILE_TYPE_NAMES.get(path.suffix.lower(), "文件")
    if not path.is_file():
        return f"{type_name} · 文件不存在或已移动"
    stat = path.stat()
    return (
        f"{type_name} · {_human_size(stat.st_size)} · "
        f"{datetime.fromtimestamp(stat.st_mtime).strftime('%m-%d %H:%M')}"
    )


def message_failure_reason(warning_text: str, parsed: dict) -> str:
    """失败原因（没有失败返回空串）。HTML 与 Kit FailureCard 共用同一判定。"""
    warning = str(warning_text or "")
    failed = is_failed_status(str(parsed.get("status") or ""))
    warning_is_failed = any(word in warning for word in _FAILURE_WORDS)
    if not (failed or warning_is_failed):
        return ""
    return (warning.strip() or display_status(str(parsed.get("status") or "")).strip()
            or "这次没能完成")


def render_generated_files(idx: int, content: str) -> str:
    """生成文件结果卡片；按钮链接在 ChatPage._on_chat_anchor_clicked 处理。"""
    paths = generated_file_paths(content)
    if not paths:
        return ""
    rows: List[str] = []
    for j, raw in enumerate(paths):
        path = Path(raw)
        name = html.escape(path.name or raw)
        meta = generated_file_meta(path)
        if path.is_file():
            actions = (
                f"<a href='openfile:{idx}:{j}' style='color:{_C_ACCENT};text-decoration:none;'>📎 打开文件</a>"
                f"&nbsp;&nbsp;<a href='openfolder:{idx}:{j}' style='color:{_C_ACCENT};text-decoration:none;'>📂 打开所在文件夹</a>"
            )
        else:
            actions = ""
        rows.append(
            f"<div style='margin:6px 0; padding:7px 9px; border:1px solid {_C_BORDER}; border-radius:7px; background-color:{_C_PANEL};'>"
            f"<div style='color:{_C_TEXT}; font-weight:600;'>📄 {name}</div>"
            f"<div style='color:{_C_MUTED}; font-size:11px; margin:2px 0;'>{meta}</div>{actions}</div>"
        )
    return (
        f"<div style='margin-top:8px; border:1px solid {_C_BORDER}; border-radius:8px; padding:8px 10px; background-color:{_C_RAISED};'>"
        f"<div style='color:{_C_TEXT}; font-weight:600;'>已生成文件</div>" + "".join(rows) + "</div>"
    )


def render_sources(sources: List[Any]) -> str:
    if not sources:
        return ""
    rows: List[str] = []
    for src in sources[:6]:
        item = src if isinstance(src, dict) else vars(src)
        title = html.escape(str(item.get("title") or "未命名来源"))
        url = str(item.get("url") or "").strip()
        domain = urlparse(url).netloc if url.lower().startswith(("http://", "https://")) else "本地资料"
        if url.lower().startswith(("http://", "https://")):
            link = f"<a href='{html.escape(url, quote=True)}' style='color:{_C_ACCENT};text-decoration:none;'>{title}</a>"
        else:
            link = f"<span style='color:{_C_MUTED};'>{title}</span>"
        rows.append(
            f"<div style='margin:2px 0; font-size:11.5px;'>🔗 {link}"
            f"<span style='color:{_C_FAINT};'> · {html.escape(domain)}</span></div>"
        )
    more = (
        f"<div style='color:{_C_FAINT};font-size:11px;'>还有 {len(sources) - 6} 条来源</div>"
        if len(sources) > 6 else ""
    )
    return f"<div style='margin-top:8px; padding-top:6px; border-top:1px solid {_C_BORDER_SOFT};'>" + "".join(rows) + more + "</div>"


class ChatMessageRenderingMixin:
    def _set_chat_empty_state(self, empty: bool) -> None:
        """空会话显示 Kit 示例卡视图，有消息时显示消息浏览器。"""
        view = getattr(self, "empty_view", None)
        display = getattr(self, "chat_display", None)
        if view is not None:
            view.setVisible(bool(empty))
        if display is not None:
            display.setVisible(not empty)
        if empty:
            self._clear_kit_cards()

    def _clear_kit_cards(self) -> None:
        """清掉 Kit 结果区里的真实控件（步骤条 / 文件卡 / 失败卡）。"""
        for widget in list(getattr(self, "_kit_cards", []) or []):
            widget.setParent(None)
            widget.deleteLater()
        if hasattr(self, "_kit_cards"):
            self._kit_cards.clear()
        self._kit_steps_sig = None
        steps = getattr(self, "kit_steps", None)
        if steps is not None:
            self._reset_step_bar([])
            steps.hide()
        strip = getattr(self, "kit_result_strip", None)
        if strip is not None:
            strip.hide()

    def _reset_step_bar(self, rows: list) -> None:
        """重设 Kit StepBar 的步骤。

        Kit `set_steps` 用 `deleteLater()` 移除旧行，旧行在事件循环处理前仍是可见子控件（会留残影），
        这里先把它们 hide 掉再重建；同样的步骤不再重复重建。
        """
        steps = getattr(self, "kit_steps", None)
        if steps is None:
            return
        signature = tuple(rows)
        if signature == getattr(self, "_kit_steps_sig", None):
            return
        self._kit_steps_sig = signature
        from PySide6.QtWidgets import QWidget as _QWidget

        for child in steps.findChildren(_QWidget):
            if child.parent() is steps:
                child.hide()
        steps.set_steps(rows)
    def _build_kit_cards(self, session: Any, idx: int) -> None:
        """把最后一条助手消息的过程/文件/失败渲染成 Kit 组件（信号复用锚点处理）。"""
        strip = getattr(self, "kit_result_strip", None)
        if strip is None:
            return
        self._clear_kit_cards()
        if session is None or not (0 <= idx < len(session.messages)):
            return
        from PySide6.QtCore import QUrl

        from perchlm.ui.components import FailureCard as KitFailureCard
        from perchlm.ui.pages.file_result_card_ex import FileResultCardEx as KitFileResultCard

        msg = session.messages[idx]
        raw = str(getattr(msg, "content", "") or "")
        parsed = parse_collab_content(raw) if raw else {}
        if not isinstance(parsed, dict):
            parsed = {}
        shown = False

        steps = list(parsed.get("steps") or [])
        if steps:
            marks = {"✅": "done", "⏳": "doing", "⚠": "fail"}
            rows = []
            for step in steps:
                if not isinstance(step, dict):
                    continue
                state = marks.get(str(step.get("icon") or ""), "todo")
                rows.append((sanitize_visible_text(str(step.get("label") or "")).strip(), "", state))
            if rows:
                self._reset_step_bar(rows)
                self.kit_steps.show()
                shown = True

        # 失败卡原因同样走人话：英文状态→中文、绝对路径→文件名（高级/简洁一致）
        reason = message_failure_reason(humanize_visible_text(str(getattr(msg, "warning", "") or "")), parsed)
        # 验收失败/未提交的轮次不出现文件卡（避免把暂存区未交付文件当成交付）
        file_paths = [] if (reason or is_failed_status(str(parsed.get("status") or ""))) else generated_file_paths(raw)
        for file_idx, raw_path in enumerate(file_paths):
            path = Path(raw_path)
            card = KitFileResultCard(path.name or raw_path, generated_file_meta(path))
            card.open_file.connect(
                lambda _checked=False, i=idx, k=file_idx: self._on_chat_anchor_clicked(
                    QUrl(f"openfile:{i}:{k}")
                )
            )
            card.open_folder.connect(
                lambda _checked=False, i=idx, k=file_idx: self._on_chat_anchor_clicked(
                    QUrl(f"openfolder:{i}:{k}")
                )
            )
            card.open_with.connect(
                lambda _checked=False, i=idx, k=file_idx: self._on_chat_anchor_clicked(
                    QUrl(f"openwith:{i}:{k}")
                )
            )
            self.kit_file_slot.addWidget(card)
            self._kit_cards.append(card)
            shown = True

        if reason:
            card = KitFailureCard(reason)
            card.retry_simple.connect(
                lambda _checked=False, i=idx: self._on_chat_anchor_clicked(QUrl(f"retry_simple:{i}"))
            )
            card.retry_same.connect(
                lambda _checked=False, i=idx: self._on_chat_anchor_clicked(QUrl(f"retry_same:{i}"))
            )
            card.show_details.connect(
                lambda _checked=False, i=idx: self._on_chat_anchor_clicked(QUrl(f"details:{i}"))
            )
            self.kit_failure_slot.addWidget(card)
            self._kit_cards.append(card)
            shown = True
            if self._is_busy():
                # 执行中防重复点击：重试按钮整体置灰，本轮结束/新结果到达后重建
                card.setEnabled(False)
                card.setToolTip("正在执行，请等待本轮结束")

        if shown:
            strip.show()

    def _render_chat(self) -> None:
        s = self._get_session()
        if not s:
            self._set_chat_empty_state(True)
            return
        blocks: List[str] = []
        dots = self._thinking_dots_text()
        total = len(s.messages)
        request_visible = (
            self._request_in_flight and self.current_session_id == self._request_session_id
        )
        advanced = bool(getattr(getattr(self, "config", None), "advanced_mode", False))
        # 只给最后一条助手消息配 Kit 组件（过程步骤 / 文件卡 / 失败卡），历史消息保持纯文本
        kit_idx = total - 1 if s.messages and s.messages[-1].role != "user" else -1
        for idx, m in enumerate(s.messages):
            is_user = m.role == "user"
            role_label = "你" if is_user else "助手"
            color = _C_MUTED if is_user else _C_TEXT
            live_last_assistant = request_visible and not is_user and idx == total - 1
            parsed = parse_collab_content(m.content) if not is_user else {"is_run": False, "final": m.content, "status": "", "steps": [], "raw": m.content}
            raw = str(m.content or "")
            shown_final = re.sub(r"\n*【已生成文件】[^\r\n]+", "", str(parsed.get("final", raw))).strip()
            if is_user:
                # 用户消息：原样显示（自己的文字不做清洗），用浅浮起底色和助手回答区分开
                content = (
                    f"<table width='100%' cellpadding='9' cellspacing='0' bgcolor='{_C_RAISED}'>"
                    f"<tr><td style='color:{_C_TEXT}; font-size:13px;'>"
                    + html.escape(shown_final).replace("\n", "<br>")
                    + "</td></tr></table>"
                )
            else:
                # 助手回答：内部路径/英文状态不外露，正文按 Markdown 渲染
                content = markdown_lite.to_html(sanitize_visible_text(shown_final))
            if live_last_assistant:
                content += self._STREAM_MARKER
            reasoning_html = ""
            if not is_user and m.reasoning:
                key = (s.session_id, idx)
                collapsed = key not in getattr(self, "_reasoning_expanded", set())
                if live_last_assistant and not m.content:
                    header = f"💭 正在思考{dots}"
                elif m.reasoning_seconds > 0:
                    secs = max(1, int(round(m.reasoning_seconds)))
                    header = f"💭 已深度思考（用时 {secs} 秒）"
                else:
                    header = "💭 思考过程"
                arrow = "▸" if collapsed else "▾"
                header_html = (
                    f"<a href='reason:{idx}' style='text-decoration:none;color:{_C_FAINT};font-size:12px;'>"
                    f"{header} {arrow}</a>"
                )
                if collapsed:
                    reasoning_html = (
                        f"<div style='margin:4px 0 6px 0; padding:4px 10px; border-left:3px solid {_C_BORDER}; background-color:{_C_PANEL};'>"
                        f"{header_html}</div>"
                    )
                else:
                    reasoning_body = html.escape(m.reasoning).replace("\n", "<br>")
                    reasoning_html = (
                        f"<div style='margin:4px 0 6px 0; padding:6px 10px; border-left:3px solid {_C_BORDER}; background-color:{_C_PANEL};'>"
                        f"{header_html}"
                        f"<div style='color:{_C_MUTED}; font-size:12px; margin-top:4px;'>{reasoning_body}</div></div>"
                    )
            if live_last_assistant and not m.content and not m.reasoning:
                content = f"<span style='color:{_C_FAINT};'>🫧 正在思考{dots}</span>"
            step_html = ""
            badge_html = ""
            details_html = ""
            failure_reason = ""
            if not is_user and parsed.get("is_run"):
                status_label = display_status(parsed.get("status", ""))
                status_color = (
                    _C_ACCENT if parsed.get("status") == "completed"
                    else (_C_WARN if is_failed_status(parsed.get("status", "")) or parsed.get("status") == "running" else _C_MUTED)
                )
                badge_html = f"<div style='margin:2px 0 5px 0; color:{status_color}; font-size:11.5px; font-weight:600;'>● {status_label}</div>"
                steps = parsed.get("steps") or []
                if steps:
                    step_html = f"<div style='margin:2px 0 7px 0; color:{_C_MUTED}; font-size:11.5px;'>" + "　→　".join(
                        f"<span style='color:{_C_WARN if s.get('icon') == '⚠' else (_C_MUTED if s.get('icon') == '⏳' else _C_ACCENT)};'>{s.get('icon', '✅')} {html.escape(str(s.get('label', '')))}</span>"
                        for s in steps
                    ) + "</div>"
                if not parsed.get("final") and parsed.get("status") == "running":
                    content = f"<span style='color:{_C_FAINT};'>正在处理，请稍候…</span>"
                key = (s.session_id, idx)
                expanded = advanced or key in getattr(self, "_run_details_expanded", set())
                details_html = (
                    f"<a name='rundetails-{idx}'></a>"
                    f"<div style='margin-top:6px;'><a href='details:{idx}' style='color:{_C_FAINT};font-size:11px;text-decoration:none;'>"
                    f"{'▾ 运行详情（收起）' if expanded else '▸ 运行详情'}</a></div>"
                )
                if expanded:
                    details_html += (
                        f"<div style='margin-top:4px; padding:7px 9px; border-left:3px solid {_C_BORDER}; background-color:{_C_PANEL}; color:{_C_MUTED}; font-size:11px;'>"
                        + render_run_details_html(raw) +
                        f"<br><a href='copydetails:{idx}' style='color:{_C_ACCENT};font-size:11px;text-decoration:none;'>📋 复制运行详情</a></div>"
                    )
            bubble = ""
            if not is_user and m.sources:
                bubble = render_sources(m.sources)
            feedback_link = ""
            if not is_user and m.feedback and advanced:
                feedback_link = (
                    f"&nbsp;&nbsp;<a href='feedback:{idx}' style='text-decoration:none;color:{_C_FAINT};font-size:11px;'>"
                    "⚠ 这条回答可能不准确</a>"
                )
            save_link = ""
            if not is_user and m.content and not parsed.get("is_run"):
                save_link = (
                    f"&nbsp;&nbsp;<a href='save:{idx}' style='text-decoration:none;color:{_C_ACCENT};font-size:11px;'>"
                    "📄 生成文件</a>"
                )
            file_card = render_generated_files(idx, raw) if not is_user else ""
            # 可见警告一律人话化（高级模式也不露 incomplete/完整路径）；原始日志只在「复制运行详情」
            warning_text = humanize_visible_text(str(getattr(m, "warning", "") or ""))
            warning_html = ""
            if not is_user and warning_text:
                warning_html = (
                    f"<div style='margin-top:6px; color:{_C_WARN}; font-size:12px;'>"
                    f"⚠ {html.escape(warning_text)}</div>"
                )
            retry_html = ""
            failed_status = is_failed_status(parsed.get("status", ""))
            failure_reason = (
                message_failure_reason(warning_text, parsed) if not is_user else ""
            )
            if not is_user and (failed_status or failure_reason):
                retry_html = (
                    "<div style='margin-top:7px; font-size:11.5px;'>"
                    f"<a href='retry_simple:{idx}' style='color:{_C_ACCENT};text-decoration:none;margin-right:12px;'>↻ 简化任务重试</a>"
                    f"<a href='retry_same:{idx}' style='color:{_C_MUTED};text-decoration:none;'>↻ 原样重试</a></div>"
                )
            if idx == kit_idx:
                # 这条消息的过程步骤 / 文件卡 / 失败卡已交给 Kit 真实控件，HTML 不再重复画
                if step_html:
                    step_html = ""
                if file_card:
                    file_card = ""
                if retry_html:
                    retry_html = ""
                    warning_html = ""
            metrics_html = ""
            if not is_user and advanced:
                metrics_text = format_inference_metrics(m.metrics)
                if metrics_text:
                    metrics_html = (
                        f"<div style='margin-top:4px; color:{_C_FAINT}; font-size:11px;'>"
                        f"⚡ {html.escape(metrics_text)}</div>"
                    )
            time_text = str(getattr(m, "created_at", "") or "")
            time_html = f"<span style='color:{_C_FAINT}; font-size:10.5px; font-weight:400;'> {html.escape(time_text[-8:] if len(time_text) >= 8 else time_text)}</span>"
            blocks.append(
                "<div style='margin:10px 3px 16px 3px;'>"
                f"<div style='color:{color}; font-size:12.5px; font-weight:700; margin-bottom:3px;'>{role_label}{time_html}</div>"
                f"<div style='font-size:13px; color:{_C_TEXT};'>{reasoning_html}{badge_html}{step_html}{content}</div>"
                f"{bubble}{feedback_link}{save_link}{file_card}{retry_html}{warning_html}{metrics_html}{details_html}</div>"
            )
        if request_visible and (not s.messages or s.messages[-1].role != "assistant"):
            blocks.append(
                "<div style='margin:10px 3px 16px 3px;'>"
                f"<div style='color:{_C_TEXT}; font-size:12.5px; font-weight:700; margin-bottom:3px;'>助手</div>"
                f"<div style='color:{_C_FAINT};'>🫧 正在思考{dots}</div></div>"
            )
        scrollbar = self.chat_display.verticalScrollBar()
        follow_bottom = bool(getattr(self, "_chat_stick_bottom", True))
        old_value = scrollbar.value()
        self._chat_scroll_programmatic = True
        try:
            self.chat_display.setHtml("".join(blocks))
            if follow_bottom:
                scrollbar.setValue(scrollbar.maximum())
            else:
                scrollbar.setValue(min(old_value, scrollbar.maximum()))
        finally:
            self._chat_scroll_programmatic = False
        if follow_bottom:
            self._schedule_chat_scroll_to_bottom()
        self._set_chat_empty_state(not s.messages and not request_visible)
        self._build_kit_cards(s, kit_idx)
        self._stream_rendered_len = (
            len(s.messages[-1].content)
            if request_visible and s.messages and s.messages[-1].role == "assistant" and s.messages[-1].content
            else -1
        )

    def _append_live_token(self, tok: str) -> bool:
        """把单个 token 追加到当前流式回答末尾，不重绘整页。"""
        if not tok:
            return True
        doc = self.chat_display.document()
        cursor = doc.find(self._STREAM_MARKER)
        if cursor.isNull():
            return False
        cursor.setPosition(cursor.selectionStart())
        for index, part in enumerate(tok.split("\n")):
            if index:
                cursor.insertHtml("<br>")
            if part:
                cursor.insertText(part)
        return True
