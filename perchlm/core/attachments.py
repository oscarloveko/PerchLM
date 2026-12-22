"""聊天附件解析：文本/代码、PDF。

图片走视觉模型的 image_url 分支，不在这里编码；这里只处理可直接转为文字的文件。
"""

from __future__ import annotations

from pathlib import Path
from typing import Tuple


MAX_ATTACHMENT_CHARS = 12000
MAX_PDF_PAGES = 40


def _truncate(text: str, limit: int) -> Tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    return text[:limit].rstrip() + "\n\n（内容过长，已截断）", True


def read_text_attachment(path: Path, limit: int = MAX_ATTACHMENT_CHARS) -> Tuple[str, bool]:
    """读取 UTF-8/GB18030 文本文件；二进制文件拒绝。"""
    if not path.is_file():
        raise FileNotFoundError(str(path))
    if path.stat().st_size > 20 * 1024 * 1024:
        raise ValueError("文本文件超过 20MB，无法附加")
    raw = path.read_bytes()
    if b"\x00" in raw[:4096]:
        raise ValueError("看起来是二进制文件，不是文本/代码")
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        text = raw.decode("utf-8", errors="replace")
    return _truncate(text.replace("\r\n", "\n").replace("\r", "\n"), limit)


def read_pdf_attachment(
    path: Path, limit: int = MAX_ATTACHMENT_CHARS, max_pages: int = MAX_PDF_PAGES
) -> Tuple[str, bool]:
    """提取 PDF 文本层；扫描件没有文本时返回空串，不做 OCR。"""
    if not path.is_file():
        raise FileNotFoundError(str(path))
    try:
        from pypdf import PdfReader
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"当前环境缺少 PDF 解析组件：{exc}") from exc
    reader = PdfReader(str(path))
    chunks = []
    for page in reader.pages[:max_pages]:
        try:
            chunks.append(page.extract_text() or "")
        except Exception:
            continue
    text = "\n\n".join(chunks).replace("\r\n", "\n").replace("\r", "\n").strip()
    return _truncate(text, limit)
