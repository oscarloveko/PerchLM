"""模块 1：知识库 / RAG — 本地向量化（含 BM25 降级）、SQLite 单文件存储、RRF 混合检索与知识库管理。"""

from __future__ import annotations

import json
import math
import re
import sqlite3
import time
import uuid
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, Iterator, List, Optional, Tuple

from extensions.common import CapabilityState, ErrorCode
from .loader import DocumentLoader, OcrRequiredError, TextChunk, TextChunker, compute_file_sha256


def _tokenize_zh_en(text: str) -> List[str]:
    """中英混合分词（英文按词、中文按单字+双字 bigram，无需外部依赖即可支持高召回 BM25）。"""
    lower = text.lower()
    en_words = re.findall(r"[a-z0-9_]+", lower)
    zh_chars = re.findall(r"[\u4e00-\u9fff]", lower)
    zh_bigrams = [zh_chars[i] + zh_chars[i + 1] for i in range(len(zh_chars) - 1)]
    return en_words + zh_chars + zh_bigrams


class LocalEmbedder:
    """本地向量化器：优先调用本地 embedding 函数（如 bge-small-zh / llama.cpp），不可用时自动降级 BM25。"""

    def __init__(self, embed_fn: Optional[Callable[[List[str]], List[List[float]]]] = None) -> None:
        self._embed_fn = embed_fn
        self.available = embed_fn is not None

    def embed(self, texts: List[str]) -> Optional[List[List[float]]]:
        if not self._embed_fn:
            self.available = False
            return None
        try:
            vecs = self._embed_fn(texts)
            self.available = True
            return vecs
        except Exception:
            self.available = False
            return None


def _cosine(a: List[float], b: List[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if (na > 0 and nb > 0) else 0.0


class SqliteKnowledgeStore:
    """单文件 SQLite 知识库存储（便携可迁移、支持损坏检测与重建）。"""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        # 用完必须显式关闭，否则 Windows 下 SQLite 文件锁会让临时目录/备份无法清理
        conn = sqlite3.connect(str(self.db_path))
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS documents (
                    doc_id TEXT PRIMARY KEY,
                    kb_id TEXT NOT NULL,
                    source_path TEXT NOT NULL,
                    file_hash TEXT NOT NULL,
                    updated_at REAL NOT NULL,
                    UNIQUE(kb_id, source_path)
                );
                CREATE TABLE IF NOT EXISTS chunks (
                    chunk_id TEXT PRIMARY KEY,
                    doc_id TEXT NOT NULL,
                    kb_id TEXT NOT NULL,
                    source_path TEXT NOT NULL,
                    text TEXT NOT NULL,
                    page INTEGER NOT NULL,
                    heading TEXT NOT NULL,
                    vector_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_chunks_kb ON chunks(kb_id);
                """
            )

    def get_document_by_path(self, kb_id: str, source_path: str) -> Optional[Tuple[str, str]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT doc_id, file_hash FROM documents WHERE kb_id=? AND source_path=?",
                (kb_id, source_path),
            ).fetchone()
            return (row[0], row[1]) if row else None

    def upsert_document(
        self, kb_id: str, doc_id: str, source_path: str, file_hash: str, chunks: List[TextChunk]
    ) -> None:
        now = time.time()
        with self._connect() as conn:
            conn.execute("DELETE FROM chunks WHERE doc_id=?", (doc_id,))
            conn.execute(
                """
                INSERT INTO documents(doc_id, kb_id, source_path, file_hash, updated_at)
                VALUES(?, ?, ?, ?, ?)
                ON CONFLICT(kb_id, source_path) DO UPDATE SET
                    doc_id=excluded.doc_id, file_hash=excluded.file_hash, updated_at=excluded.updated_at
                """,
                (doc_id, kb_id, source_path, file_hash, now),
            )
            conn.executemany(
                """
                INSERT INTO chunks(chunk_id, doc_id, kb_id, source_path, text, page, heading, vector_json)
                VALUES(?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        c.chunk_id,
                        doc_id,
                        kb_id,
                        source_path,
                        c.text,
                        c.page,
                        c.heading,
                        json.dumps(c.vector),
                    )
                    for c in chunks
                ],
            )

    def delete_document(self, kb_id: str, source_path: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT doc_id FROM documents WHERE kb_id=? AND source_path=?",
                (kb_id, source_path),
            ).fetchone()
            if not row:
                return False
            conn.execute("DELETE FROM chunks WHERE doc_id=?", (row[0],))
            conn.execute("DELETE FROM documents WHERE doc_id=?", (row[0],))
            return True

    def list_sources(self, kb_id: str) -> List[str]:
        with self._connect() as conn:
            return [r[0] for r in conn.execute("SELECT source_path FROM documents WHERE kb_id=?", (kb_id,))]

    def load_chunks(self, kb_id: str) -> List[TextChunk]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT chunk_id, doc_id, kb_id, source_path, text, page, heading, vector_json FROM chunks WHERE kb_id=?",
                (kb_id,),
            ).fetchall()
        res: List[TextChunk] = []
        for cid, did, kid, sp, txt, pg, hdg, vjson in rows:
            res.append(
                TextChunk(
                    chunk_id=cid,
                    doc_id=did,
                    kb_id=kid,
                    source_path=sp,
                    text=txt,
                    page=pg,
                    heading=hdg,
                    vector=json.loads(vjson) if vjson else [],
                )
            )
        return res

    def reset_kb(self, kb_id: str) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM chunks WHERE kb_id=?", (kb_id,))
            conn.execute("DELETE FROM documents WHERE kb_id=?", (kb_id,))


@dataclass
class RetrievalHit:
    chunk: TextChunk
    score: float
    method: str  # "hybrid_rrf" | "bm25_fallback"


class KnowledgeBaseManager:
    """知识库总控：导入/增量更新/删除/重建索引/RRF 混合检索与提示词注入。"""

    def __init__(
        self,
        db_path: Path,
        embedder: Optional[LocalEmbedder] = None,
        chunk_size: int = 400,
        overlap: int = 50,
    ) -> None:
        self.store = SqliteKnowledgeStore(db_path)
        self.loader = DocumentLoader()
        self.chunker = TextChunker(chunk_size=chunk_size, overlap=overlap)
        self.embedder = embedder or LocalEmbedder(None)
        self.state = CapabilityState(name="kb_rag")

    def import_file(self, kb_id: str, file_path: Path) -> Dict[str, object]:
        """导入单文件并执行 SHA256 增量去重。"""
        if not self.state.enabled:
            return {"status": "disabled", "code": ErrorCode.DISABLED.value}

        fp = Path(file_path).resolve()
        fhash = compute_file_sha256(fp)
        existing = self.store.get_document_by_path(kb_id, str(fp))
        if existing and existing[1] == fhash:
            return {"status": "skipped_unchanged", "source_path": str(fp), "chunks": 0}

        doc_id = existing[0] if existing else str(uuid.uuid4())
        try:
            segments = self.loader.load(fp)
        except OcrRequiredError as exc:
            self.state.record("WARN", ErrorCode.KB_OCR_REQUIRED, str(exc), path=str(fp))
            raise

        chunks = self.chunker.split_segments(segments, kb_id=kb_id, doc_id=doc_id, source_path=str(fp))
        vecs = self.embedder.embed([c.text for c in chunks])
        if vecs is None:
            self.state.degraded = True
            self.state.status_text = "语义检索不可用，已降级为 BM25 关键词检索"
            self.state.record("WARN", ErrorCode.KB_EMBEDDER_FALLBACK, self.state.status_text)
        else:
            for c, v in zip(chunks, vecs):
                c.vector = v
            self.state.degraded = False
            self.state.status_text = "语义 + BM25 混合检索就绪"

        self.store.upsert_document(kb_id, doc_id, str(fp), fhash, chunks)
        self.state.record("INFO", ErrorCode.OK, f"已入库 {fp.name}（{len(chunks)} 块）")
        return {"status": "indexed", "source_path": str(fp), "chunks": len(chunks), "degraded": self.state.degraded}

    def delete_file(self, kb_id: str, file_path: Path) -> bool:
        return self.store.delete_document(kb_id, str(Path(file_path).resolve()))

    def rebuild_index(self, kb_id: str) -> Dict[str, int]:
        """从所有已记录的源文件全量重建索引。"""
        sources = self.store.list_sources(kb_id)
        self.store.reset_kb(kb_id)
        rebuilt = missing = 0
        for sp in sources:
            p = Path(sp)
            if p.exists():
                self.import_file(kb_id, p)
                rebuilt += 1
            else:
                missing += 1
        return {"rebuilt": rebuilt, "missing": missing}

    def search(
        self,
        kb_id: str,
        query: str,
        *,
        top_k: int = 5,
        min_score: float = 0.01,
    ) -> List[RetrievalHit]:
        """向量相似度 + BM25 RRF 混合检索；无向量时自动降级 BM25。"""
        if not self.state.enabled:
            return []
        chunks = self.store.load_chunks(kb_id)
        if not chunks or not query.strip():
            return []

        # 1. BM25 评分
        q_tokens = _tokenize_zh_en(query)
        doc_tokens = [_tokenize_zh_en(c.text) for c in chunks]
        n_docs = len(chunks)
        avgdl = sum(len(t) for t in doc_tokens) / max(1, n_docs)
        df: Counter[str] = Counter()
        for toks in doc_tokens:
            for tok in set(toks):
                df[tok] += 1

        bm25_scores: List[Tuple[int, float]] = []
        k1, b = 1.5, 0.75
        for idx, toks in enumerate(doc_tokens):
            tf = Counter(toks)
            dl = len(toks)
            s = 0.0
            for qt in q_tokens:
                if qt not in tf:
                    continue
                idf = math.log(1.0 + (n_docs - df[qt] + 0.5) / (df[qt] + 0.5))
                freq = tf[qt]
                s += idf * (freq * (k1 + 1.0)) / (freq + k1 * (1.0 - b + b * dl / max(1.0, avgdl)))
            if s > 0:
                bm25_scores.append((idx, s))
        bm25_scores.sort(key=lambda x: x[1], reverse=True)

        # 2. 向量评分（若可用）
        q_vecs = self.embedder.embed([query])
        vec_scores: List[Tuple[int, float]] = []
        use_vector = q_vecs is not None and len(q_vecs) == 1 and any(c.vector for c in chunks)
        if use_vector:
            qv = q_vecs[0]  # type: ignore[index]
            for idx, c in enumerate(chunks):
                if c.vector:
                    sim = _cosine(qv, c.vector)
                    if sim > 0.15:
                        vec_scores.append((idx, sim))
            vec_scores.sort(key=lambda x: x[1], reverse=True)

        # 3. RRF 融合（k=60）或 BM25 降级输出
        if use_vector:
            rrf: Dict[int, float] = {}
            for rank, (idx, _) in enumerate(vec_scores[: top_k * 3], start=1):
                rrf[idx] = rrf.get(idx, 0.0) + 1.0 / (60 + rank)
            for rank, (idx, _) in enumerate(bm25_scores[: top_k * 3], start=1):
                rrf[idx] = rrf.get(idx, 0.0) + 1.0 / (60 + rank)
            ranked = sorted(rrf.items(), key=lambda x: x[1], reverse=True)
            return [
                RetrievalHit(chunk=chunks[idx], score=round(score, 4), method="hybrid_rrf")
                for idx, score in ranked[:top_k]
                if score >= min_score
            ]

        self.state.degraded = True
        self.state.status_text = "语义检索不可用，已降级为 BM25 关键词检索"
        return [
            RetrievalHit(chunk=chunks[idx], score=round(score, 4), method="bm25_fallback")
            for idx, score in bm25_scores[:top_k]
            if score >= min_score
        ]

    @staticmethod
    def build_grounded_prompt(query: str, hits: List[RetrievalHit]) -> str:
        """2.3 注入规则：有命中才拼接资料段落并要求标注来源；无命中不注入。"""
        if not hits:
            return query
        ref_lines = ["【本地知识库参考资料】"]
        for i, h in enumerate(hits, start=1):
            fname = Path(h.chunk.source_path).name
            ref_lines.append(f"[{i}] 来源：{fname}（第 {h.chunk.page} 页 · {h.chunk.heading or '正文'}）\n{h.chunk.text}")
        ref_lines.append(
            "\n请严格依据上述资料作答，并在引用处标注来源编号（如 [1]）；若资料不足以回答，请明确说明资料不足，切勿编造。"
        )
        ref_lines.append(f"\n用户问题：{query}")
        return "\n\n".join(ref_lines)
