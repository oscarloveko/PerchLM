"""轻量 Markdown → HTML（Qt 富文本能吃的那一小撮，不引第三方依赖）。

只服务对话正文：标题、加粗/斜体、行内代码、代码块、列表、引用、分隔线、链接。
块级语法先按原始行判断，再对文本做 HTML 转义 + 行内格式，避免模型输出里的尖括号破坏渲染。
"""

from __future__ import annotations

import html
import re
from typing import List

_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
_ORDERED = re.compile(r"^\s*(\d+)[.)]\s+(.*)$")
_UNORDERED = re.compile(r"^\s*[-*•]\s+(.*)$")
_FENCE = re.compile(r"^\s*```\s*([\w+-]*)\s*$")
_HR = re.compile(r"^\s*([-*_])\1{2,}\s*$")
_QUOTE = re.compile(r"^\s*>\s?(.*)$")
_INLINE_CODE = re.compile(r"`([^`]+)`")
_BOLD = re.compile(r"\*\*(.+?)\*\*")
_ITALIC = re.compile(r"(?<!\*)\*([^*\n]+)\*(?!\*)")
_STRIKE = re.compile(r"~~(.+?)~~")
_LINK = re.compile(r"\[([^\]]+)\]\((https?://[^\s)]+)\)")


def _inline(raw_text: str) -> str:
    """先转义再做行内格式，输入是原始 Markdown 文本。"""
    text = html.escape(raw_text)
    text = _INLINE_CODE.sub(lambda m: f"<code style='background:#101211;padding:1px 3px;'>{m.group(1)}</code>", text)
    text = _LINK.sub(lambda m: f"<a href='{m.group(2)}' style='text-decoration:none;'>{m.group(1)}</a>", text)
    text = _BOLD.sub(lambda m: f"<b>{m.group(1)}</b>", text)
    text = _STRIKE.sub(lambda m: f"<s>{m.group(1)}</s>", text)
    text = _ITALIC.sub(lambda m: f"<i>{m.group(1)}</i>", text)
    return text


def to_html(text: str) -> str:
    """把一段 Markdown 转成 Qt 富文本 HTML（块级元素用 p/ul/ol/pre/div）。"""
    raw = str(text or "")
    if not raw.strip():
        return ""
    out: List[str] = []
    in_fence = False
    in_code: List[str] = []
    list_kind = ""  # "ul" / "ol"
    paragraph: List[str] = []

    def flush_paragraph() -> None:
        if paragraph:
            out.append("<p style='margin:2px 0 6px 0;'>" + "<br>".join(_inline(x) for x in paragraph) + "</p>")
            paragraph.clear()

    def close_list() -> None:
        nonlocal list_kind
        if list_kind:
            out.append(f"</{list_kind}>")
            list_kind = ""

    for line in raw.split("\n"):
        fence = _FENCE.match(line)
        if fence:
            if in_fence:
                out.append(
                    "<pre style='margin:4px 0 8px 0; padding:8px 10px; background:#101211;"
                    " font-family:Consolas,monospace; font-size:12px;'>"
                    + html.escape("\n".join(in_code))
                    + "</pre>"
                )
                in_code.clear()
                in_fence = False
            else:
                flush_paragraph()
                close_list()
                in_fence = True
            continue
        if in_fence:
            in_code.append(line)
            continue

        if not line.strip():
            flush_paragraph()
            close_list()
            continue

        if _HR.match(line):
            flush_paragraph()
            close_list()
            out.append("<hr style='border:none; border-top:1px solid #2E3330; margin:8px 0;'>")
            continue

        heading = _HEADING.match(line)
        if heading:
            flush_paragraph()
            close_list()
            level = len(heading.group(1))
            size = {1: 17, 2: 15.5, 3: 14.5}.get(level, 13.5)
            out.append(
                f"<p style='margin:10px 0 4px 0; font-size:{size}px; font-weight:600;'>"
                + _inline(heading.group(2).strip())
                + "</p>"
            )
            continue

        quote = _QUOTE.match(line)
        if quote:
            flush_paragraph()
            close_list()
            out.append(
                "<div style='margin:4px 0; padding:2px 10px; border-left:3px solid #2E3330;'>"
                + _inline(quote.group(1))
                + "</div>"
            )
            continue

        ordered = _ORDERED.match(line)
        unordered = _UNORDERED.match(line)
        if ordered or unordered:
            flush_paragraph()
            kind = "ol" if ordered else "ul"
            if list_kind and list_kind != kind:
                close_list()
            if not list_kind:
                out.append(f"<{kind} style='margin:2px 0 6px 0;'>")
                list_kind = kind
            body = ordered.group(2) if ordered else unordered.group(1)
            out.append(f"<li>{_inline(body.strip())}</li>")
            continue

        close_list()
        paragraph.append(line)

    if in_fence and in_code:
        out.append(
            "<pre style='margin:4px 0 8px 0; padding:8px 10px; background:#101211;"
            " font-family:Consolas,monospace; font-size:12px;'>" + html.escape("\n".join(in_code)) + "</pre>"
        )
    flush_paragraph()
    close_list()
    return "".join(out)
