"""本轮要求、历史与长期记忆的显式分层。

本模块只做确定性解析，不依赖 UI；主流程用它生成本轮约束快照，
避免旧轮次的字数、格式、主题被搜索提示或聊天历史意外继承。
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from perchlm.core.config import DEFAULT_APP_HOME
from perchlm.core.search_rules import clean_search_query, context_needs_previous


_EXPLICIT_LOCAL_RE = re.compile(
    r"不要联网|不用联网|别联网|不要搜索|不用搜索|别搜索|只根据我给的材料|"
    r"仅根据我给的材料|只依据我给的材料|根据上文|根据上面的内容|凭你的知识"
)
_EXPLICIT_SEARCH_RE = re.compile(r"联网搜索|上网搜|网上搜|帮我搜一下|帮我查一下网上|搜一下最新")
_MIN_CHARS_RE = re.compile(r"(?:不少于|至少|不低于|要|写|共)?\s*(\d{2,5})\s*字")
# 上限/约数语境（“不超过 2000 字”“800 字左右”“控制在 500 字以内”“大约 800 字”）不是硬性下限。
_CHAR_BOUND_BEFORE_RE = re.compile(
    r"(?:不超过|不得超过|不要超过|别超过|不能超过|不高于|最多|至多|控制在|上限|封顶|大约|大概|大?约)"
    r"[^，,。.!！?？;；\n]{0,4}$"
)
_CHAR_BOUND_AFTER_RE = re.compile(r"^\s*(?:以内|以下|之内|左右|上下|封顶|为上限)")
_REMEMBER_RE = re.compile(
    r"(?:长期记住|记住|以后都按|以后都按照|以后一律按)[：:，,\s]*(.+)$",
    re.S,
)
_MEMORY_RECALL_RE = re.compile(r"长期记忆|按之前记住|按以前记住|按记住的|按之前说的要求")


@dataclass
class TurnConstraints:
    topic: str = ""
    min_chars: int = 0
    file_format: str = ""  # docx / pptx / md / txt
    web_policy: str = "auto"  # auto / local_only / search
    explicit_local: bool = False
    follow_up: bool = False
    inherited_topic: str = ""

    def is_empty(self) -> bool:
        return not (
            self.topic
            or self.min_chars
            or self.file_format
            or self.web_policy != "auto"
        )

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class RequestScope:
    current_request: str
    turn_constraints: TurnConstraints
    history_allowed: bool = False
    history_refs: List[str] = field(default_factory=list)
    long_term_memories: List[Dict[str, Any]] = field(default_factory=list)
    forbidden_topics: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)

    @property
    def min_chars(self) -> int:
        return int(self.turn_constraints.min_chars or 0)

    @property
    def topic(self) -> str:
        return self.turn_constraints.topic

    @property
    def file_format(self) -> str:
        return self.turn_constraints.file_format

    def describe(self) -> str:
        parts = [f"当前请求：{self.current_request[:160]}"]
        c = self.turn_constraints
        if c.topic:
            parts.append(f"主题：{c.topic}")
        parts.append(f"格式：{c.file_format or '普通文字'}")
        parts.append(f"字数：不少于{c.min_chars}字" if c.min_chars else "字数：未指定")
        if c.web_policy == "local_only":
            parts.append("联网：明确不联网/仅用给定材料")
        elif c.web_policy == "search":
            parts.append("联网：明确要求检索")
        else:
            parts.append("联网：按任务判断")
        parts.append("历史：" + ("已使用最近对话" if self.history_allowed else "未继承上一轮要求"))
        if self.history_refs:
            parts.append("引用历史：" + "、".join(self.history_refs))
        if self.long_term_memories:
            parts.append("长期记忆：" + "；".join(str(m.get("text") or "") for m in self.long_term_memories)[:240])
        if c.inherited_topic:
            parts.append(f"继承主题：{c.inherited_topic}")
        return "；".join(parts)


def _message_value(message: Any, key: str, default: Any = "") -> Any:
    if isinstance(message, dict):
        return message.get(key, default)
    return getattr(message, key, default)


def _detect_format(text: str) -> str:
    value = text or ""
    if re.search(r"(?i)(\.pptx|(?<![a-z])ppt(?![a-z])|幻灯片|演示文稿|课件)", value):
        return "pptx"
    if re.search(r"(?i)(\.docx|(?<![a-z])word(?![a-z])|(?<![a-z])doc(?![a-z]))", value):
        return "docx"
    if re.search(r"(?i)(\.md\b|markdown)", value):
        return "md"
    if re.search(r"(?i)(\.txt\b|纯文本)", value):
        return "txt"
    return ""


_TOPIC_NOISE = {
    "要", "需", "需要", "不要", "不用", "别", "这段话", "这段", "材料", "内容",
    "只根据我给", "只根据我给的材料", "根据我给", "根据我给的材料", "根据上文",
    "仅根据我给的材料", "只依据我给的材料", "不要联网", "不联网", "不要搜索",
}


def _extract_topic(text: str) -> str:
    raw = (text or "").strip()
    if not raw:
        return ""
    if raw in {"重写一篇", "重写", "继续", "继续上面的讨论", "写上面我给出的那个议题"}:
        return ""
    cleaned = clean_search_query(raw)
    if cleaned in {"重写一篇", "重写", "继续", "继续上面的讨论", "上面那个议题"}:
        return ""
    tokens = [tok for tok in re.split(r"\s+", cleaned) if tok and tok not in _TOPIC_NOISE]
    cleaned = " ".join(tokens).strip(" ，,。.!！?？;；:：")
    if cleaned in _TOPIC_NOISE or len(cleaned) < 2:
        return ""
    return cleaned[:120]


def extract_turn_constraints(text: str, inherited: Optional[TurnConstraints] = None) -> TurnConstraints:
    """解析单句约束；仅当调用方确认 follow_up 时才使用 inherited。"""
    raw = (text or "").strip()
    follow_up = context_needs_previous(raw)
    explicit_local = bool(_EXPLICIT_LOCAL_RE.search(raw))
    if explicit_local:
        web_policy = "local_only"
    elif _EXPLICIT_SEARCH_RE.search(raw):
        web_policy = "search"
    elif inherited is not None and follow_up:
        web_policy = inherited.web_policy
    else:
        web_policy = "auto"

    chars: List[int] = []
    explicit_cap = False
    for match in _MIN_CHARS_RE.finditer(raw):
        value = int(match.group(1))
        if value > 100000:
            continue
        before = raw[max(0, match.start() - 10):match.start()]
        after = raw[match.end():match.end() + 6]
        if _CHAR_BOUND_BEFORE_RE.search(before) or _CHAR_BOUND_AFTER_RE.search(after):
            # 上限/约数只限制“别写太长”，不能当硬性下限去逼模型续写；同时它也是本轮明确的字数要求，不再继承旧下限。
            explicit_cap = True
            continue
        chars.append(value)
    min_chars = max(chars) if chars else 0
    file_format = _detect_format(raw)
    topic = _extract_topic(raw)
    inherited_topic = ""
    use_inherited = inherited is not None and follow_up
    if use_inherited:
        if not topic and inherited.topic:
            topic = inherited.topic
            inherited_topic = inherited.topic
        elif inherited.topic and raw in {"重写一篇", "继续上面的讨论", "继续", "写上面我给出的那个议题"}:
            topic = inherited.topic
            inherited_topic = inherited.topic
        if not min_chars and inherited.min_chars and not explicit_cap:
            min_chars = inherited.min_chars
        if not file_format and inherited.file_format:
            file_format = inherited.file_format
        if web_policy == "auto" and inherited.web_policy != "auto":
            web_policy = inherited.web_policy
    return TurnConstraints(
        topic=topic,
        min_chars=min_chars,
        file_format=file_format,
        web_policy=web_policy,
        explicit_local=explicit_local,
        follow_up=follow_up,
        inherited_topic=inherited_topic,
    )


class LongTermMemoryStore:
    """只保存用户明确说“记住/以后都按”的条目；JSON 容错，可查看和删除。"""

    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = Path(path) if path is not None else DEFAULT_APP_HOME / "long_term_memory.json"
        self.last_error = ""

    def load(self) -> List[Dict[str, Any]]:
        self.last_error = ""
        if not self.path.exists():
            return []
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8-sig"))
            items = raw.get("memories", []) if isinstance(raw, dict) else raw
            if not isinstance(items, list):
                raise ValueError("memories 不是数组")
            result: List[Dict[str, Any]] = []
            seen: set[str] = set()
            for item in items:
                if not isinstance(item, dict):
                    continue
                text = str(item.get("text") or "").strip()
                mid = str(item.get("id") or "").strip()
                if not text or not mid or mid in seen:
                    continue
                seen.add(mid)
                result.append({
                    "id": mid,
                    "text": text[:500],
                    "scope": str(item.get("scope") or "global"),
                    "enabled": bool(item.get("enabled", True)),
                    "created_at": str(item.get("created_at") or ""),
                    "source": str(item.get("source") or "user_explicit"),
                })
            return result
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"长期记忆读取失败：{exc}"
            return []

    def _save(self, items: List[Dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        try:
            tmp.write_text(
                json.dumps({"version": 1, "memories": items}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            tmp.replace(self.path)
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass

    def remember_explicit(self, text: str, *, scope: str = "global") -> Optional[Dict[str, Any]]:
        match = _REMEMBER_RE.search((text or "").strip())
        if not match:
            return None
        value = match.group(1).strip(" 。.!！?？\n\t")
        if len(value) < 2:
            return None
        items = self.load()
        existing = next((m for m in items if m.get("text") == value and m.get("scope") == scope), None)
        if existing is not None:
            return existing
        now = dt.datetime.now().isoformat(timespec="seconds")
        mid = "mem_" + hashlib.sha256(f"{scope}|{value}|{now}".encode("utf-8")).hexdigest()[:12]
        item = {
            "id": mid,
            "text": value[:500],
            "scope": scope or "global",
            "enabled": True,
            "created_at": now,
            "source": "user_explicit",
        }
        items.append(item)
        self._save(items)
        return item

    def delete(self, memory_id: str) -> bool:
        items = self.load()
        kept = [m for m in items if m.get("id") != memory_id]
        if len(kept) == len(items):
            return False
        self._save(kept)
        return True

    def active(self, scope: str = "global") -> List[Dict[str, Any]]:
        return [
            m for m in self.load()
            if m.get("enabled", True) and m.get("scope") in {scope, "global"}
        ]

    def for_request(self, text: str, scope: str = "global") -> List[Dict[str, Any]]:
        """显式长期记忆对本轮生效；作用域过滤（global + 当前作用域）。"""
        return self.active(scope)


def build_request_scope(
    current_text: str,
    messages: Iterable[Any],
    *,
    memory_store: Optional[LongTermMemoryStore] = None,
    memory_scope: str = "global",
) -> RequestScope:
    """根据当前轮与历史生成隔离快照；新主题不会继承旧约束。"""
    history = list(messages or [])
    follow_up = context_needs_previous(current_text)
    previous_constraints: Optional[TurnConstraints] = None
    history_refs: List[str] = []
    forbidden: List[str] = []

    if follow_up:
        prior_users = [
            str(_message_value(m, "content", "") or "").strip()
            for m in history
            if str(_message_value(m, "role", "")) == "user"
            and str(_message_value(m, "content", "") or "").strip()
        ]
        for prior in prior_users[-2:]:
            history_refs.append(prior[:120])
            prior_constraint = extract_turn_constraints(prior)
            if prior_constraint.topic and prior_constraint.topic not in forbidden:
                forbidden.append(prior_constraint.topic)
        if prior_users:
            previous_constraints = extract_turn_constraints(prior_users[-1])

    constraints = extract_turn_constraints(current_text, previous_constraints if follow_up else None)
    if constraints.topic and constraints.topic in forbidden:
        forbidden = [t for t in forbidden if t != constraints.topic]
    memories = memory_store.for_request(current_text, scope=memory_scope) if memory_store else []

    parts = [(current_text or "").strip()]
    if constraints.inherited_topic and constraints.inherited_topic not in parts[0]:
        parts.append(f"继承主题：{constraints.inherited_topic}")
    if constraints.min_chars:
        parts.append(f"本轮字数要求：不少于{constraints.min_chars}字")
    if constraints.file_format:
        parts.append(f"本轮文件格式：{constraints.file_format}")
    if constraints.web_policy == "local_only":
        parts.append("本轮要求：不联网，仅依据给定材料或现有知识")
    if memories:
        parts.append("长期记忆（用户明确要求长期遵守）：" + "；".join(str(m["text"]) for m in memories))
    current_request = "\n".join(part for part in parts if part).strip()

    notes: List[str] = []
    if not follow_up:
        notes.append("新主题/独立请求：未读取上一轮约束")
    elif constraints.inherited_topic:
        notes.append(f"明确追问：继承主题 {constraints.inherited_topic}")
    else:
        notes.append("明确追问：仅按当前句明确要求执行")
    return RequestScope(
        current_request=current_request,
        turn_constraints=constraints,
        history_allowed=bool(follow_up and history_refs),
        history_refs=history_refs,
        long_term_memories=memories,
        forbidden_topics=forbidden,
        notes=notes,
    )


def scope_min_chars(scope: Optional[RequestScope], fallback_text: str = "") -> int:
    if scope is not None:
        return int(scope.min_chars or 0)
    return extract_turn_constraints(fallback_text).min_chars
