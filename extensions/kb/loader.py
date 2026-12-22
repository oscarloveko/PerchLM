"""模块 1：知识库 / RAG — 文档解析器（txt / md / html / docx / pdf）与智能分块器。"""

from __future__ import annotations

import hashlib
import re
import uuid
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Callable, List, Optional


class OcrRequiredError(RuntimeError):
    """扫描版 PDF 未提取到可用文本时抛出，提醒用户需要 OCR，不静默失败。"""


@dataclass
class ParsedSegment:
    text: str
    page: int = 1
    heading: str = ""


@dataclass
class TextChunk:
    chunk_id: str
    doc_id: str
    kb_id: str
    source_path: str
    text: str
    page: int = 1
    heading: str = ""
    vector: List[float] = field(default_factory=list)


class _SimpleHtmlExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._skip = False
        self.parts: List[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in ("script", "style"):
            self._skip = True

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style"):
            self._skip = False
        if tag in ("p", "div", "br", "li", "h1", "h2", "h3", "tr"):
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip and data.strip():
            self.parts.append(data.strip())


def compute_file_sha256(file_path: Path) -> str:
    h = hashlib.sha256()
    with file_path.open("rb") as f:
        while True:
            buf = f.read(1024 * 1024)
            if not buf:
                break
            h.update(buf)
    return h.hexdigest()


class DocumentLoader:
    """离线本地文档解析器：支持 txt / md / html / docx / pdf，超大文件支持进度与取消回调。"""

    SUPPORTED_EXTS = {".txt", ".md", ".markdown", ".html", ".htm", ".docx", ".pdf"}

    def load(
        self,
        file_path: Path,
        *,
        on_progress: Optional[Callable[[int, int], None]] = None,
        should_cancel: Optional[Callable[[], bool]] = None,
    ) -> List[ParsedSegment]:
        ext = file_path.suffix.lower()
        if ext not in self.SUPPORTED_EXTS:
            raise ValueError(f"不支持的文档格式：{ext}")
        if ext in (".txt", ".md", ".markdown"):
            return self._load_text_or_md(file_path)
        if ext in (".html", ".htm"):
            return self._load_html(file_path)
        if ext == ".docx":
            return self._load_docx(file_path)
        if ext == ".pdf":
            return self._load_pdf(file_path, on_progress=on_progress, should_cancel=should_cancel)
        return []

    def _load_text_or_md(self, file_path: Path) -> List[ParsedSegment]:
        raw = file_path.read_text(encoding="utf-8", errors="ignore")
        segments: List[ParsedSegment] = []
        current_heading = ""
        buf: List[str] = []
        for line in raw.splitlines():
            m = re.match(r"^#{1,6}\s+(.+)$", line.strip())
            if m:
                if buf:
                    segments.append(ParsedSegment(text="\n".join(buf).strip(), page=1, heading=current_heading))
                    buf = []
                current_heading = m.group(1).strip()
            else:
                buf.append(line)
        if buf:
            text = "\n".join(buf).strip()
            if text:
                segments.append(ParsedSegment(text=text, page=1, heading=current_heading))
        return segments or [ParsedSegment(text=raw.strip(), page=1, heading="")]

    def _load_html(self, file_path: Path) -> List[ParsedSegment]:
        parser = _SimpleHtmlExtractor()
        parser.feed(file_path.read_text(encoding="utf-8", errors="ignore"))
        text = re.sub(r"\n{2,}", "\n", " ".join(parser.parts)).strip()
        return [ParsedSegment(text=text, page=1, heading=file_path.stem)] if text else []

    def _load_docx(self, file_path: Path) -> List[ParsedSegment]:
        """零外部依赖直接解析 DOCX 的 word/document.xml。"""
        with zipfile.ZipFile(file_path, "r") as zf:
            xml_bytes = zf.read("word/document.xml")
        root = ET.fromstring(xml_bytes)
        ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
        paras: List[str] = []
        for p in root.findall(".//w:p", ns):
            texts = [t.text for t in p.findall(".//w:t", ns) if t.text]
            if texts:
                paras.append("".join(texts))
        joined = "\n".join(paras).strip()
        return [ParsedSegment(text=joined, page=1, heading=file_path.stem)] if joined else []

    def _load_pdf(
        self,
        file_path: Path,
        *,
        on_progress: Optional[Callable[[int, int], None]] = None,
        should_cancel: Optional[Callable[[], bool]] = None,
    ) -> List[ParsedSegment]:
        try:
            import pypdf  # type: ignore
        except ImportError as exc:
            raise RuntimeError("解析 PDF 需要安装 pypdf（pip install pypdf）。") from exc

        reader = pypdf.PdfReader(str(file_path))
        total_pages = len(reader.pages)
        segments: List[ParsedSegment] = []
        extracted_chars = 0
        for idx, page in enumerate(reader.pages, start=1):
            if should_cancel and should_cancel():
                raise InterruptedError("用户取消了大文件解析")
            txt = (page.extract_text() or "").strip()
            if txt:
                extracted_chars += len(txt)
                segments.append(ParsedSegment(text=txt, page=idx, heading=f"第 {idx} 页"))
            if on_progress:
                on_progress(idx, total_pages)

        if total_pages > 0 and extracted_chars < 10:
            raise OcrRequiredError(
                f"文件「{file_path.name}」共 {total_pages} 页但未检测到可提取文本，疑似扫描版 PDF，请先执行 OCR 识别后再导入。"
            )
        return segments


class TextChunker:
    """按 300~500 字（默认 400 字）、重叠 50 字切分文本并保留标题与页码元数据。"""

    def __init__(self, chunk_size: int = 400, overlap: int = 50) -> None:
        self.chunk_size = max(100, chunk_size)
        self.overlap = max(0, min(overlap, self.chunk_size // 2))

    def split_segments(
        self,
        segments: List[ParsedSegment],
        *,
        kb_id: str,
        doc_id: str,
        source_path: str,
    ) -> List[TextChunk]:
        chunks: List[TextChunk] = []
        step = max(1, self.chunk_size - self.overlap)
        for seg in segments:
            clean = re.sub(r"[ \t]+", " ", seg.text).strip()
            if not clean:
                continue
            start = 0
            while start < len(clean):
                piece = clean[start : start + self.chunk_size].strip()
                if piece:
                    chunks.append(
                        TextChunk(
                            chunk_id=str(uuid.uuid4()),
                            doc_id=doc_id,
                            kb_id=kb_id,
                            source_path=source_path,
                            text=piece,
                            page=seg.page,
                            heading=seg.heading,
                        )
                    )
                if start + self.chunk_size >= len(clean):
                    break
                start += step
        return chunks
