"""把助手生成的文字整理成真正能打开的文档文件。

当前支持 Word（.docx）、PowerPoint（.pptx）、Markdown 和纯文本。
这些文件由应用排版生成：报告/总结的正文来自模型回答，PPT 会把
Markdown 标题拆成幻灯片。排版在本地完成，不经过网络。
"""

from __future__ import annotations

import datetime as dt
import os
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from perchlm.core.config import DEFAULT_APP_HOME
from perchlm.core.response_contract import (
    extract_deliverable_text,
    validate_final_answer,
    validate_generated_file,
)


def _clean_inline(text: str) -> str:
    text = re.sub(r"!\[([^\]]*)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = text.replace("**", "").replace("__", "").replace("`", "")
    return re.sub(r"\s+", " ", text).strip()


def _safe_name(text: str, fallback: str = "PerchLM_文档") -> str:
    name = re.sub(r'[\\/:*?"<>|]+', "_", (text or "").strip())
    name = re.sub(r"\s+", " ", name).strip(" ._")
    return (name or fallback)[:48]


def _first_title(content: str, title: str = "") -> str:
    for line in (content or "").splitlines():
        s = line.strip()
        m = re.match(r"^#{1,3}\s+(.+)$", s)
        if m:
            candidate = _clean_inline(m.group(1))
            if candidate:
                return candidate[:80]
        if s:
            candidate = _clean_inline(s)
            if candidate:
                return candidate[:80]
    return (title or "PerchLM 文档").strip()[:80]


def _set_run_font(run: Any, size: Optional[float] = None, bold: Optional[bool] = None) -> None:
    run.font.name = "Microsoft YaHei"
    if size is not None:
        run.font.size = size
    if bold is not None:
        run.font.bold = bold
    try:
        from docx.oxml.ns import qn

        run._element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), "微软雅黑")
    except Exception:
        pass


def _docx_export(content: str, title: str, path: Path, sources: Sequence[Dict[str, Any]]) -> None:
    from docx import Document
    from docx.shared import Cm, Pt, RGBColor
    from docx.enum.text import WD_ALIGN_PARAGRAPH

    doc = Document()
    normal = doc.styles["Normal"]
    normal.font.name = "Microsoft YaHei"
    normal.font.size = Pt(11)
    try:
        from docx.oxml.ns import qn

        normal.element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), "微软雅黑")
    except Exception:
        pass
    for section in doc.sections:
        section.top_margin = section.bottom_margin = Cm(1.8)
        section.left_margin = section.right_margin = Cm(2.0)

    heading = doc.add_paragraph()
    heading.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = heading.add_run(title)
    _set_run_font(run, Pt(24), True)
    run.font.color.rgb = RGBColor(0x0F, 0x3D, 0x5C)
    meta = doc.add_paragraph()
    meta.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _set_run_font(
        meta.add_run(f"由 PerchLM 生成 · {dt.datetime.now().strftime('%Y-%m-%d %H:%M')}"),
        Pt(9),
        False,
    )
    meta.runs[0].font.color.rgb = RGBColor(0x6B, 0x72, 0x80)

    in_code = False
    code_font = "Consolas"
    for raw_line in (content or "").splitlines():
        stripped = raw_line.rstrip()
        if stripped.strip().startswith("```"):
            in_code = not in_code
            continue
        if not stripped.strip():
            continue
        if in_code:
            p = doc.add_paragraph()
            r = p.add_run(stripped)
            r.font.name = code_font
            r.font.size = Pt(9)
            continue
        m = re.match(r"^(#{1,6})\s+(.+)$", stripped.strip())
        if m:
            text = _clean_inline(m.group(2))
            level = max(1, min(len(m.group(1)) - 1, 4))
            if _clean_inline(text) == _clean_inline(title) and len(m.group(1)) == 1:
                continue
            heading = doc.add_heading(level=level)
            _set_run_font(heading.add_run(text), Pt(16 - level), True)
            continue
        if re.match(r"^\s*[-*+]\s+", stripped):
            text = _clean_inline(re.sub(r"^\s*[-*+]\s+", "", stripped))
            doc.add_paragraph(text, style="List Bullet")
            continue
        if re.match(r"^\s*\d+[.)、]\s+", stripped):
            text = _clean_inline(re.sub(r"^\s*\d+[.)、]\s+", "", stripped))
            doc.add_paragraph(text, style="List Number")
            continue
        doc.add_paragraph(_clean_inline(stripped))

    if sources:
        doc.add_heading(level=2)
        _set_run_font(doc.paragraphs[-1].add_run("参考来源"), Pt(13), True)
        for i, src in enumerate(sources, 1):
            src_title = str(src.get("title", "") or "")
            src_url = str(src.get("url", "") or "")
            doc.add_paragraph(f"[{i}] {src_title}  {src_url}")
    doc.save(str(path))


def _split_bullets(text: str, max_chars: int = 90) -> List[str]:
    text = _clean_inline(text)
    if not text:
        return []
    if len(text) <= max_chars:
        return [text]
    parts = re.split(r"(?<=[。！？；;.!?])\s*", text)
    out: List[str] = []
    current = ""
    for part in parts:
        if not part:
            continue
        if len(current) + len(part) <= max_chars:
            current += part
        else:
            if current:
                out.append(current)
            while len(part) > max_chars:
                out.append(part[:max_chars])
                part = part[max_chars:]
            current = part
    if current:
        out.append(current)
    return out


def _slide_outline(content: str, title: str) -> Tuple[str, List[Tuple[str, List[str]]]]:
    """把助手回答拆成封面标题 + [(幻灯片标题, [要点...]), ...]。"""
    main_title = title or ""
    slides: List[Tuple[str, List[str]]] = []
    current_title: Optional[str] = None
    current_bullets: List[str] = []
    preamble: List[str] = []
    in_code = False

    def flush() -> None:
        nonlocal current_title, current_bullets
        if current_title is not None:
            slides.append((current_title, current_bullets[:8]))
        current_title = None
        current_bullets = []

    for raw in (content or "").splitlines():
        stripped = raw.strip()
        if not stripped:
            continue
        if stripped.startswith("```"):
            in_code = not in_code
            continue
        if in_code:
            if current_title is not None:
                current_bullets.append(_clean_inline(stripped))
            continue
        m = re.match(r"^(#{1,6})\s+(.+)$", stripped)
        if m:
            heading = _clean_inline(m.group(2))
            if len(m.group(1)) == 1:
                if not main_title or not slides:
                    main_title = heading
                continue
            if not heading:
                continue
            flush()
            current_title = heading
            continue
        m_slide = re.match(
            r"^(?:第\s*\d+\s*页|幻灯片\s*\d+|Slide\s*\d+|slide\s*\d+)\s*[:：.、\-]?\s*(.+)$",
            stripped,
        )
        if m_slide:
            heading = _clean_inline(m_slide.group(1))
            if heading:
                flush()
                current_title = heading
                continue
        m_bold = re.match(r"^\*\*(.+?)\*\*\s*$", stripped)
        if m_bold:
            heading = _clean_inline(m_bold.group(1))
            if heading and len(heading) <= 60:
                flush()
                current_title = heading
                continue
        if current_title is None:
            preamble.append(stripped)
        else:
            bullet = re.sub(r"^\s*(?:[-*+]|\d+[.)、])\s+", "", stripped)
            current_bullets.extend(_split_bullets(bullet))
    flush()

    if not main_title:
        main_title = title or "PerchLM 演示"
    if preamble:
        preamble_bullets: List[str] = []
        for line in preamble:
            text = _clean_inline(re.sub(r"^\s*(?:[-*+]|\d+[.)、])\s+", "", line))
            if text and len(text) <= 160:
                preamble_bullets.extend(_split_bullets(text))
        if preamble_bullets and not slides:
            slides.append(("概述", preamble_bullets[:8]))
    if not slides:
        # 没有 Markdown 标题时，把正文按句子拆成每页 4 条要点。
        plain = _clean_inline(re.sub(r"[#*_`>|]", " ", content or ""))
        pieces: List[str] = []
        for paragraph in re.split(r"\n+|(?<=[。！？])", content or ""):
            pieces.extend(_split_bullets(paragraph))
        chunks = [p for p in pieces if p]
        for i in range(0, len(chunks), 4):
            slides.append((f"要点 {i // 4 + 1}", chunks[i : i + 4]))
    if not slides:
        slides.append(("内容", ["（助手回答没有可用的正文内容）"]))
    return _clean_inline(main_title)[:80] or "PerchLM 演示", slides[:30]


def _pptx_export(content: str, title: str, path: Path, sources: Sequence[Dict[str, Any]]) -> None:
    from pptx import Presentation
    from pptx.util import Inches, Pt
    from pptx.dml.color import RGBColor
    from pptx.enum.text import PP_ALIGN, MSO_ANCHOR

    main_title, slides = _slide_outline(content, title)
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    blank = prs.slide_layouts[6]
    BG = RGBColor(15, 23, 42)
    ACCENT = RGBColor(56, 189, 248)
    TEXT = RGBColor(241, 245, 249)
    MUTED = RGBColor(148, 163, 184)

    def add_bg(slide: Any) -> None:
        fill = slide.background.fill
        fill.solid()
        fill.fore_color.rgb = BG

    def add_text(slide: Any, left: float, top: float, width: float, height: float, text: str,
                 size: float, color: Any, bold: bool = False, align: Any = PP_ALIGN.LEFT) -> Any:
        box = slide.shapes.add_textbox(Inches(left), Inches(top), Inches(width), Inches(height))
        tf = box.text_frame
        tf.word_wrap = True
        tf.margin_left = tf.margin_right = Inches(0.05)
        tf.margin_top = tf.margin_bottom = Inches(0.02)
        p = tf.paragraphs[0]
        p.alignment = align
        run = p.add_run()
        run.text = text
        run.font.name = "Microsoft YaHei"
        run.font.size = Pt(size)
        run.font.bold = bold
        run.font.color.rgb = color
        return box

    # 封面
    cover = prs.slides.add_slide(blank)
    add_bg(cover)
    bar = cover.shapes.add_shape(1, Inches(0.8), Inches(1.7), Inches(0.12), Inches(2.3))
    bar.fill.solid()
    bar.fill.fore_color.rgb = ACCENT
    bar.line.fill.background()
    add_text(cover, 1.15, 1.7, 11.2, 1.9, main_title, 34, TEXT, True)
    add_text(cover, 1.15, 3.85, 11.2, 0.5, "由 PerchLM 本地模型生成 · 自动排版", 16, MUTED)
    add_text(cover, 1.15, 6.55, 11.2, 0.4, dt.datetime.now().strftime("%Y-%m-%d"), 12, MUTED)

    # 内容页
    for i, (slide_title, bullets) in enumerate(slides, 1):
        slide = prs.slides.add_slide(blank)
        add_bg(slide)
        accent = slide.shapes.add_shape(1, Inches(0.6), Inches(0.52), Inches(0.1), Inches(0.7))
        accent.fill.solid()
        accent.fill.fore_color.rgb = ACCENT
        accent.line.fill.background()
        add_text(slide, 0.9, 0.42, 11.8, 0.9, slide_title, 26, TEXT, True)
        box = slide.shapes.add_textbox(Inches(0.95), Inches(1.55), Inches(11.6), Inches(5.3))
        tf = box.text_frame
        tf.word_wrap = True
        tf.margin_left = tf.margin_right = Inches(0.05)
        if not bullets:
            bullets = ["（本页没有要点）"]
        for j, bullet in enumerate(bullets[:8]):
            p = tf.paragraphs[0] if j == 0 else tf.add_paragraph()
            p.space_after = Pt(10)
            p.line_spacing = 1.12
            r = p.add_run()
            r.text = "• " + str(bullet)
            r.font.name = "Microsoft YaHei"
            r.font.size = Pt(19 if len(str(bullet)) < 55 else 16)
            r.font.color.rgb = TEXT
        add_text(slide, 12.0, 6.85, 0.8, 0.35, str(i).zfill(2), 11, MUTED, False, PP_ALIGN.RIGHT)

    if sources:
        slide = prs.slides.add_slide(blank)
        add_bg(slide)
        add_text(slide, 0.9, 0.5, 11.8, 0.9, "参考来源", 26, TEXT, True)
        box = slide.shapes.add_textbox(Inches(0.95), Inches(1.6), Inches(11.6), Inches(5.2))
        tf = box.text_frame
        tf.word_wrap = True
        for j, src in enumerate(list(sources)[:8]):
            p = tf.paragraphs[0] if j == 0 else tf.add_paragraph()
            p.space_after = Pt(8)
            r = p.add_run()
            r.text = f"[{j + 1}] {str(src.get('title', '') or '')}  {str(src.get('url', '') or '')}"
            r.font.name = "Microsoft YaHei"
            r.font.size = Pt(12)
            r.font.color.rgb = MUTED
    prs.save(str(path))


def default_export_dir() -> Path:
    path = DEFAULT_APP_HOME / "exports"
    path.mkdir(parents=True, exist_ok=True)
    return path


def generate_document(
    content: str,
    kind: str,
    *,
    title: str = "",
    sources: Optional[Sequence[Dict[str, Any]]] = None,
    output_dir: Optional[Path] = None,
    filename_stem: str = "",
    expected_topic: str = "",
    forbidden_topics: Optional[Sequence[str]] = None,
    min_chars: int = 0,
    exact_name: bool = False,
) -> Path:
    """生成文档并返回路径。kind: docx / pptx / md / txt。

    生成前后都验收正文；先写同目录临时文件，通过验收后原子改名，旧文件不覆盖。
    """
    kind = (kind or "docx").lower().lstrip(".")
    if kind not in {"docx", "pptx", "md", "txt"}:
        raise ValueError(f"不支持的导出格式：{kind}")
    text = extract_deliverable_text((content or "").strip())
    if not text:
        raise ValueError("助手回答为空、只有 JSON/思考过程或协议无效，不能生成文件。")
    validation = validate_final_answer(
        text,
        expected_topic=expected_topic,
        forbidden_topics=forbidden_topics or (),
        min_chars=min_chars,
    )
    if not validation.ok:
        raise ValueError("文件生成前验收失败：" + validation.message)
    directory = Path(output_dir) if output_dir is not None else default_export_dir()
    directory.mkdir(parents=True, exist_ok=True)
    doc_title = _first_title(text, title) if not title else title
    safe = _safe_name(filename_stem or doc_title)
    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    if exact_name and filename_stem:
        # 显式文件名（契约产物）：不追加时间戳；覆盖前按既有规则备份旧文件。
        path = directory / f"{safe}.{kind}"
        if path.exists():
            backup_dir = directory / ".perchlm_backups"
            try:
                backup_dir.mkdir(parents=True, exist_ok=True)
                backup = backup_dir / f"{path.name}.{stamp}_{dt.datetime.now().microsecond}.bak"
                backup.write_bytes(path.read_bytes())
            except OSError:
                pass
    else:
        path = directory / f"{safe}_{stamp}.{kind}"
        suffix = 1
        while path.exists():
            path = directory / f"{safe}_{stamp}_{suffix}.{kind}"
            suffix += 1
    temp_path = directory / f".{path.stem}.tmp.{kind}"
    source_list = list(sources or [])
    try:
        if kind == "docx":
            _docx_export(text, doc_title, temp_path, source_list)
        elif kind == "pptx":
            _pptx_export(text, doc_title, temp_path, source_list)
        elif kind == "md":
            lines = [f"# {doc_title}", "", text, ""]
            if source_list:
                lines += ["## 参考来源", ""]
                for i, src in enumerate(source_list, 1):
                    lines.append(f"{i}. [{src.get('title', '')}]({src.get('url', '')})")
                lines.append("")
            temp_path.write_text("\n".join(lines), encoding="utf-8")
        else:
            lines = [doc_title, "=" * 48, "", text, ""]
            if source_list:
                lines += ["参考来源：", ""]
                for i, src in enumerate(source_list, 1):
                    lines.append(f"{i}. {src.get('title', '')} - {src.get('url', '')}")
                lines.append("")
            temp_path.write_text("\n".join(lines), encoding="utf-8")

        # 用真实解析库重新打开临时文件；验收失败则临时文件不进入交付路径。
        post = validate_generated_file(
            temp_path,
            expected_topic=expected_topic,
            forbidden_topics=forbidden_topics or (),
            min_chars=0,
        )
        if not post.ok:
            raise ValueError("生成文件验收失败：" + post.message)
        os.replace(temp_path, path)
    finally:
        if temp_path.exists():
            try:
                temp_path.unlink()
            except OSError:
                pass
    return path
