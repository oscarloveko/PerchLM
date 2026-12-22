"""搜索来源注册表与可信度（任务书目标 F）。

- 搜索层返回 SourceRecord{id, url(规范化), title, published_at, retrieved_at, snippet_hash}；
- 模型只能引用 id，程序展开为 URL 并用 citations_resolve 校验；
- 去重（剥跟踪参数）、独立域名统计、日期与时间范围匹配；
- 内置抓取标 experimental；正式选项 BYO API Key（Brave/Tavily/Serper）与 SearXNG；
- 缓存按时间敏感度分 TTL，“最新”类不吃长缓存。
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import time
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from perchlm.core.atomic_store import AtomicJsonStore

TRACKING_PARAMS = frozenset({
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
    "fbclid", "gclid", "msclkid", "spm", "scm", "from", "_hsenc", "mc_cid", "mc_eid",
})
TIME_SENSITIVE_WORDS = ("最新", "今天", "刚刚", "2026", "本周", "本月", "latest", "today", "now", "recent")
TTL_BY_SENSITIVITY = {"latest": 0, "general": 30, "evergreen": 720}  # 分钟；最新类不吃缓存


def normalize_url(url: str, *, redirect_resolver=None) -> str:
    """规范化 URL：去跟踪参数、去默认端口与 fragment、必要时解析跳转。"""
    text = str(url or "").strip()
    if not text:
        return ""
    if redirect_resolver is not None:
        text = str(redirect_resolver(text) or text)
    try:
        parsed = urllib.parse.urlsplit(text)
    except Exception:
        return text
    scheme = "https" if (parsed.scheme or "https").lower() in {"http", "https"} else parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    if not host:
        return text
    port = parsed.port
    netloc = host if (port is None or (scheme == "https" and port == 443) or (scheme == "http" and port == 80)) else f"{host}:{port}"
    query = [
        (k, v) for k, v in urllib.parse.parse_qsl(parsed.query, keep_blank_values=False)
        if k.lower() not in TRACKING_PARAMS
    ]
    path = re.sub(r"/{2,}", "/", parsed.path or "/").rstrip("/") or "/"
    return urllib.parse.urlunsplit((scheme, netloc, path, urllib.parse.urlencode(query), ""))


def domain_of(url: str) -> str:
    try:
        return (urllib.parse.urlsplit(str(url)).hostname or "").lower()
    except Exception:
        return ""


def snippet_hash(snippet: str) -> str:
    normalized = re.sub(r"\s+", " ", str(snippet or "")).strip().lower()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:20]


@dataclass
class SourceRecord:
    id: str
    url: str
    title: str = ""
    published_at: str = ""
    retrieved_at: str = field(default_factory=lambda: dt.datetime.now().isoformat(timespec="seconds"))
    snippet: str = ""
    snippet_hash: str = ""
    trust_tier: str = "builtin_experimental"
    domain: str = ""

    def __post_init__(self) -> None:
        self.url = normalize_url(self.url)
        self.domain = domain_of(self.url)
        self.snippet_hash = self.snippet_hash or snippet_hash(self.snippet)

    def to_presearch_line(self) -> str:
        return f"[{self.id}] {self.title} ({self.domain}) — {self.snippet[:360]}"


class SourceRegistry:
    """去重后的来源注册表；id 是模型唯一允许引用的凭证。"""

    def __init__(self, records: Optional[Iterable[SourceRecord]] = None) -> None:
        self.records: Dict[str, SourceRecord] = {}
        self._by_url: Dict[str, str] = {}
        self._by_hash: Dict[str, str] = {}
        self._seq = 0
        for record in records or []:
            self.register(record)

    def register(self, record: SourceRecord) -> SourceRecord:
        norm = normalize_url(record.url)
        if not norm:
            raise ValueError("source url 不能为空")
        by_url = self._by_url.get(norm)
        if by_url:
            return self.records[by_url]
        by_hash = self._by_hash.get(record.snippet_hash)
        if by_hash and record.snippet_hash:
            return self.records[by_hash]
        self._seq += 1
        new_id = record.id or f"S{self._seq}"
        if new_id in self.records:
            new_id = f"S{self._seq}_{new_id}"
        stored = SourceRecord(
            id=new_id, url=norm, title=record.title,
            published_at=record.published_at, retrieved_at=record.retrieved_at,
            snippet=record.snippet, snippet_hash=record.snippet_hash,
            trust_tier=record.trust_tier, domain=domain_of(norm),
        )
        self.records[new_id] = stored
        self._by_url[norm] = new_id
        if stored.snippet_hash:
            self._by_hash[stored.snippet_hash] = new_id
        return stored

    def ids(self) -> List[str]:
        return sorted(self.records)

    def get(self, source_id: str) -> Optional[SourceRecord]:
        return self.records.get(str(source_id))

    @property
    def distinct_domains(self) -> List[str]:
        return sorted({r.domain for r in self.records.values() if r.domain})

    def date_matches(self, source_id: str, *, before: str = "", after: str = "") -> bool:
        record = self.records.get(str(source_id))
        if not record or not record.published_at:
            return False
        day = record.published_at[:10]
        if before and day > before[:10]:
            return False
        if after and day < after[:10]:
            return False
        return True

    def to_presearch(self) -> Dict[str, Any]:
        return {
            "context": "\n".join(r.to_presearch_line() for r in self.records.values()),
            "source_ids": self.ids(),
            "sources": [asdict(r) for r in self.records.values()],
            "distinct_domains": self.distinct_domains,
        }


def time_sensitivity(query: str) -> str:
    text = str(query or "").lower()
    if any(word.lower() in text for word in TIME_SENSITIVE_WORDS):
        return "latest"
    return "general"


class SearchCache:
    """按时间敏感度分 TTL 的缓存（最新类不吃长缓存）。"""

    def __init__(self) -> None:
        self._items: Dict[str, Tuple[float, Any]] = {}

    def get(self, key: str, *, sensitivity: str = "general") -> Optional[Any]:
        entry = self._items.get(key)
        if not entry:
            return None
        created, value = entry
        ttl = TTL_BY_SENSITIVITY.get(sensitivity, TTL_BY_SENSITIVITY["general"]) * 60
        if ttl <= 0 or time.time() - created > ttl:
            self._items.pop(key, None)
            return None
        return value

    def put(self, key: str, value: Any) -> None:
        self._items[key] = (time.time(), value)


@dataclass
class SearchProviderConfig:
    mode: str = "builtin_experimental"  # builtin_experimental | byo_api | searxng
    provider: str = "brave"  # brave | tavily | serper（byo_api）
    api_key: str = ""
    searxng_url: str = ""
    timeout_sec: float = 8.0

    @property
    def trust_tier(self) -> str:
        if self.mode == "byo_api":
            return "byo_api"
        if self.mode == "searxng":
            return "searxng"
        return "builtin_experimental"

    def query(self, question: str, *, limit: int = 5) -> List[Dict[str, Any]]:
        """执行搜索请求（mock 友好，统一返回原始条目列表）。"""
        if self.mode == "searxng":
            if not self.searxng_url:
                raise ValueError("SearXNG 地址未配置")
            sep = "&" if "?" in self.searxng_url else "?"
            url = f"{self.searxng_url}{sep}q={urllib.parse.quote(question)}&format=json"
            headers = {"User-Agent": "PerchLM/4.0"}
            if self.api_key:
                headers["Authorization"] = f"Bearer {self.api_key}"
        elif self.mode == "byo_api":
            if not self.api_key:
                raise ValueError("BYO API Key 未配置")
            endpoints = {
                "brave": ("https://api.search.brave.com/res/v1/web/search", {"X-Subscription-Token": self.api_key}, "q"),
                "tavily": ("https://api.tavily.com/search", {"Content-Type": "application/json"}, "query"),
                "serper": ("https://google.serper.dev/search", {"X-API-KEY": self.api_key, "Content-Type": "application/json"}, "q"),
            }
            if self.provider not in endpoints:
                raise ValueError(f"未知搜索商: {self.provider}")
            base, headers, param = endpoints[self.provider]
            url = f"{base}?{param}={urllib.parse.quote(question)}&count={limit}"
        else:
            if not self.searxng_url:
                raise ValueError("内置抓取为实验性来源，正式使用请配置 SearXNG 或 BYO API Key")
            url = self.searxng_url
            headers = {"User-Agent": "PerchLM/4.0"}
        request = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(request, timeout=self.timeout_sec) as response:
            raw = json.loads(response.read().decode("utf-8", errors="replace"))
        if self.mode == "byo_api" and self.provider == "tavily":
            items = raw.get("results") or []
        elif self.mode == "byo_api" and self.provider == "brave":
            items = (raw.get("web") or {}).get("results") or raw.get("results") or []
        elif self.mode == "byo_api" and self.provider == "serper":
            items = raw.get("organic") or []
        else:
            items = raw.get("results") or []
        return [dict(item) for item in items[:limit]]


def build_source_registry(
    question: str,
    provider: Optional[SearchProviderConfig] = None,
    *,
    cache: Optional[SearchCache] = None,
    url_resolver=None,
) -> SourceRegistry:
    """从搜索结果构建去重注册表；缓存 TTL 按时间敏感度。"""
    cfg = provider or SearchProviderConfig()
    sensitivity = time_sensitivity(question)
    cache_key = f"{cfg.mode}|{cfg.provider}|{question}"
    cached = cache.get(cache_key, sensitivity=sensitivity) if cache else None
    items = cached if cached is not None else cfg.query(question)
    if cache is not None and cached is None:
        cache.put(cache_key, items)
    registry = SourceRegistry()
    for item in items:
        url = normalize_url(str(item.get("url") or item.get("link") or ""), redirect_resolver=url_resolver)
        if not url:
            continue
        registry.register(SourceRecord(
            id=str(item.get("id") or ""),
            url=url,
            title=str(item.get("title") or ""),
            published_at=str(item.get("published_at") or item.get("publishedDate") or ""),
            snippet=str(item.get("snippet") or item.get("content") or ""),
            trust_tier=cfg.trust_tier,
        ))
    return registry
