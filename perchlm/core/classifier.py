"""软件内置的联网/闲聊语义分类调度系统（按《PerchLM 软件端优化提示词方案·终版》实现）。

L1 分类调用：本地模型独立调用，只输出 need_search / casual / confidence / reason。
L2 代码校验：JSON/字段校验、矛盾修正、按模型档位置信度路由，低置信走澄清反问。
L3 回答模板：qa_with_search / qa / casual_chat / complain / clarify + 防硬凹约束。
L4 本机反馈：user_fewshot.json 私有示例库、去重/上限/淘汰/语义无关的相似选取、
   统计与离线评测。所有学习只通过上下文 few-shot，不修改模型权重。
"""

from __future__ import annotations

import json
import os
import re
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.request import Request, urlopen

from .config import DEFAULT_APP_HOME


# ---------------------------------------------------------------------------
# 模型分档（按模型名解析参数量，阈值/样例数走配置表）
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class TierConfig:
    accept_threshold: float
    fallback_threshold: float
    max_user_examples: int
    baseline_examples: int


TIER_CONFIG: Dict[str, TierConfig] = {
    "small": TierConfig(0.80, 0.50, 2, 13),
    "medium": TierConfig(0.75, 0.40, 3, 13),
    "large": TierConfig(0.65, 0.35, 4, 13),
}


def parse_model_tier(model_name: str) -> str:
    """<3B=small，3~10B=medium，≥10B=large；解析不到默认 medium。"""
    text = model_name or ""
    values = [float(m) for m in re.findall(r"(\d+(?:\.\d+)?)\s*[bB](?![A-Za-z0-9])", text)]
    if not values:
        return "medium"
    params = max(values)
    if params < 3:
        return "small"
    if params < 10:
        return "medium"
    return "large"


def tier_config(model_name: str) -> TierConfig:
    return TIER_CONFIG[parse_model_tier(model_name)]


# ---------------------------------------------------------------------------
# L1：分类器提示词、出厂基线样例、JSON Schema
# ---------------------------------------------------------------------------

CLASSIFIER_SYSTEM_TEMPLATE = """你是一个文本分类器，结合整句话的语义、语气和语境判断，不要只看单个词。只输出合法 JSON，禁止任何解释、寒暄、Markdown 或多余文字。

任务：判断用户消息是否需要联网、是否属于闲聊整活。只做下面两个判断，不要做情绪分析，不要识别具体梗，不要解释含义。

字段定义：
- need_search: 布尔。仅当问题依赖实时/外部可变信息（天气、比分、价格、新闻、最新动态、赛事结果、政策、需核验的外部事实）时为 true；静态常识、代码、翻译、概念、问候、吐槽、整活、反话、创意、主观想法一律 false。
- casual: 布尔。当消息是闲聊、口语整活、吐槽发泄、反话调侃、无明确求解诉求时为 true；有明确问题或任务诉求时为 false。
- confidence: 0.0~1.0 的浮点数。语境模糊、拿不准就给低分。
- reason: 一句话简短理由，不超过 20 字。

判断提醒：
- 不要因为句子里出现某个词就机械归类，要结合整句是在认真提问还是随口整活。
- 短句、口语、感叹、吐槽、反话，通常按 casual 处理且不要联网；但如果句子有明确任务诉求（翻译、写作、解释概念、写代码等），即使很短也按 casual=false 处理。
- 拿不准是否需要联网时，need_search 给 false，并降低 confidence。

基线样例：
{baseline}

【本机修正样例（程序动态插入）】
{fewshot}

现在判断下面的用户消息，只输出 JSON。"""

# 出厂基线样例（覆盖文档基线与评测集中的典型短句边界：实时、静态常识/代码/解释/翻译/写作、全部 casual 类型）。
BASELINE_EXAMPLES: List[Tuple[str, Dict[str, Any]]] = [
    ("今天北京天气怎么样", {"need_search": True, "casual": False, "confidence": 0.95, "reason": "实时天气"}),
    ("昨晚比赛比分", {"need_search": True, "casual": False, "confidence": 0.94, "reason": "实时赛事结果"}),
    ("最新款 iPhone 多少钱", {"need_search": True, "casual": False, "confidence": 0.93, "reason": "实时价格"}),
    ("1+1等于几", {"need_search": False, "casual": False, "confidence": 0.98, "reason": "静态常识"}),
    ("帮我写一段 Python 排序", {"need_search": False, "casual": False, "confidence": 0.96, "reason": "代码任务"}),
    ("解释一下相对论", {"need_search": False, "casual": False, "confidence": 0.96, "reason": "概念解释"}),
    ("翻译这句话", {"need_search": False, "casual": False, "confidence": 0.96, "reason": "翻译任务"}),
    ("随便写个故事", {"need_search": False, "casual": False, "confidence": 0.92, "reason": "创意写作"}),
    ("牛来", {"need_search": False, "casual": True, "confidence": 0.70, "reason": "短句口语整活"}),
    ("这软件也太卡了", {"need_search": False, "casual": True, "confidence": 0.88, "reason": "吐槽发泄"}),
    ("可真厉害啊", {"need_search": False, "casual": True, "confidence": 0.70, "reason": "反话调侃，按闲聊处理"}),
    ("你好", {"need_search": False, "casual": True, "confidence": 0.95, "reason": "问候闲聊"}),
    ("666", {"need_search": False, "casual": True, "confidence": 0.85, "reason": "口语感叹"}),
]

# 模型调用时用于约束输出结构的 wire schema。
CLASSIFICATION_SCHEMA: Dict[str, Any] = {
    "type": "json_schema",
    "json_schema": {
        "name": "text_classification",
        "strict": True,
        "schema": {
            "type": "object",
            "required": ["need_search", "casual", "confidence", "reason"],
            "properties": {
                "need_search": {"type": "boolean"},
                "casual": {"type": "boolean"},
                "confidence": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                "reason": {"type": "string", "maxLength": 40},
            },
            "additionalProperties": False,
        },
    },
}


def format_examples(examples: List[Tuple[str, Dict[str, Any]]]) -> str:
    parts = []
    for query, output in examples:
        parts.append(f"用户：{query}\n{json.dumps(output, ensure_ascii=False, separators=(',', ':'))}")
    return "\n".join(parts) if parts else "（无）"


def build_classifier_prompt(baseline_limit: int, user_examples: List["FewShotExample"]) -> str:
    baseline = format_examples(BASELINE_EXAMPLES[: max(1, baseline_limit)])
    fewshot_pairs: List[Tuple[str, Dict[str, Any]]] = []
    for ex in user_examples:
        fewshot_pairs.append(
            (
                ex.text,
                {
                    "need_search": bool(ex.need_search),
                    "casual": bool(ex.casual),
                    "confidence": 0.95,
                    "reason": "用户反馈修正",
                },
            )
        )
    fewshot = format_examples(fewshot_pairs)
    return CLASSIFIER_SYSTEM_TEMPLATE.format(baseline=baseline, fewshot=fewshot)


def build_classifier_messages(
    query: str,
    user_examples: Optional[List["FewShotExample"]] = None,
    baseline_limit: int = 9,
) -> List[Dict[str, str]]:
    return [
        {"role": "system", "content": build_classifier_prompt(baseline_limit, user_examples or [])},
        {"role": "user", "content": query},
    ]


# ---------------------------------------------------------------------------
# L4：本机用户示例库（user_fewshot.json）
# ---------------------------------------------------------------------------

def _normalize_text_key(text: str) -> str:
    return re.sub(r"[\s，。！？、,.!?;；:：~～\"'“”‘’]+", "", (text or "").strip().lower())


def _char_bigrams(text: str) -> set:
    compact = _normalize_text_key(text)
    return {compact[i : i + 2] for i in range(max(0, len(compact) - 1))}


def _lexical_similarity(a: str, b: str) -> float:
    ga = _char_bigrams(a)
    gb = _char_bigrams(b)
    if not ga or not gb:
        return 0.0
    return len(ga & gb) / len(ga | gb)


@dataclass
class FewShotExample:
    id: str
    text: str
    need_search: bool
    casual: bool
    note: str = ""
    created_at: float = field(default_factory=time.time)
    hit_count: int = 0


class UserFewShotStore:
    """本机私有示例库：按 text 去重、上限 200、淘汰最旧最少命中、原子写入。"""

    MAX_ENTRIES = 200

    def __init__(self, path: Optional[Path] = None, max_entries: int = MAX_ENTRIES) -> None:
        self.path = Path(path) if path is not None else (DEFAULT_APP_HOME / "user_fewshot.json")
        self.max_entries = max(1, int(max_entries))
        self.persist_enabled = True
        self.records: List[FewShotExample] = []
        self.load()

    def load(self) -> None:
        self.records = []
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return
        items: List[Any] = []
        if isinstance(raw, dict):
            items = raw.get("records", raw.get("entries", []))
        elif isinstance(raw, list):
            items = raw
        if not isinstance(items, list):
            return
        by_key: Dict[str, FewShotExample] = {}
        for item in items:
            if not isinstance(item, dict):
                continue
            text = str(item.get("text", item.get("query", ""))).strip()
            if not text:
                continue
            casual = item.get("casual")
            if not isinstance(casual, bool):
                # 兼容旧版 intent 字段（无 casual 字段时按标签推断）
                intent = str(item.get("intent", ""))
                casual = intent in ("玩梗", "反话阴阳", "吐槽", "问候", "创意")
            try:
                created = float(item.get("created_at", time.time()))
            except (TypeError, ValueError):
                created = time.time()
            ex = FewShotExample(
                id=str(item.get("id") or uuid.uuid4().hex),
                text=text[:300],
                need_search=bool(item.get("need_search", False)),
                casual=bool(casual),
                note=str(item.get("note", ""))[:200],
                created_at=created,
                hit_count=max(0, int(item.get("hit_count", 0) or 0)),
            )
            key = _normalize_text_key(ex.text)
            if not key:
                continue
            if key not in by_key or ex.created_at >= by_key[key].created_at:
                by_key[key] = ex
        records = sorted(by_key.values(), key=lambda e: e.created_at)
        if len(records) > self.max_entries:
            records = records[-self.max_entries :]
        self.records = records

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 2,
            "records": [asdict(r) for r in self.records],
        }
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    def _enforce_limit(self) -> None:
        if len(self.records) <= self.max_entries:
            return
        ordered = sorted(self.records, key=lambda r: (r.hit_count, r.created_at))
        drop = len(ordered) - self.max_entries
        dropped = {id(r) for r in ordered[:drop]}
        self.records = [r for r in self.records if id(r) not in dropped]

    def add_or_update(
        self,
        text: str,
        need_search: bool,
        casual: bool,
        note: str = "",
    ) -> str:
        q = (text or "").strip()
        if not q:
            raise ValueError("用户原文不能为空")
        key = _normalize_text_key(q)
        for ex in self.records:
            if _normalize_text_key(ex.text) == key:
                ex.need_search = bool(need_search)
                ex.casual = bool(casual)
                if note:
                    ex.note = note[:200]
                self.save()
                return "updated"
        self.records.append(
            FewShotExample(
                id=uuid.uuid4().hex,
                text=q[:300],
                need_search=bool(need_search),
                casual=bool(casual),
                note=(note or "")[:200],
            )
        )
        self._enforce_limit()
        self.save()
        return "added"

    def select_examples(self, query: str, max_n: int) -> List[FewShotExample]:
        """字面相似度 + 新近程度排序挑选本机修正样例（不使用弱模型做相似判断）。"""
        if not self.records or max_n <= 0:
            return []
        now = time.time()
        scored: List[Tuple[float, FewShotExample]] = []
        for rec in self.records:
            similarity = _lexical_similarity(query, rec.text)
            recency = 1.0 / (1.0 + max(0.0, now - rec.created_at) / 86400.0)
            scored.append((0.7 * similarity + 0.3 * recency, rec))
        scored.sort(key=lambda pair: (-pair[0], -pair[1].created_at))
        chosen = [rec for _, rec in scored[:max_n]]
        for rec in chosen:
            rec.hit_count += 1
        if chosen and self.persist_enabled:
            self.save()
        return chosen

    def stats(self) -> Dict[str, int]:
        return {
            "records": len(self.records),
            "casual": sum(1 for r in self.records if r.casual),
            "need_search": sum(1 for r in self.records if r.need_search),
            "hits": sum(r.hit_count for r in self.records),
        }


# ---------------------------------------------------------------------------
# L2：解析校验 + 路由
# ---------------------------------------------------------------------------

@dataclass
class ParsedClassification:
    valid: bool
    need_search: bool = False
    casual: bool = False
    confidence: float = 0.0
    reason: str = ""
    error: str = ""


@dataclass
class RoutingDecision:
    action: str  # qa_with_search | qa | casual_chat | complain | clarify
    need_search: bool
    casual: bool
    confidence: float
    reason: str
    source: str  # classifier | conservative | fallback
    tier: str
    model_name: str
    query: str
    corrected: str = ""
    error: str = ""

    def feedback_meta(self) -> Dict[str, Any]:
        return {
            "query": self.query,
            "action": self.action,
            "need_search": self.need_search,
            "casual": self.casual,
            "confidence": self.confidence,
            "reason": self.reason,
            "source": self.source,
            "tier": self.tier,
            "corrected": self.corrected,
        }


def parse_classification(content: str) -> ParsedClassification:
    """严格校验模型 JSON；失败返回 valid=False（由路由层走澄清兜底）。"""
    raw = (content or "").strip()
    match = re.search(r"\{.*\}", raw, re.DOTALL)
    if not match:
        return ParsedClassification(valid=False, error="JSON 格式错误")
    try:
        obj = json.loads(match.group(0))
    except Exception:
        return ParsedClassification(valid=False, error="JSON 解析失败")
    if not isinstance(obj, dict):
        return ParsedClassification(valid=False, error="JSON 顶层不是对象")
    required = {"need_search", "casual", "confidence", "reason"}
    if not required.issubset(obj.keys()):
        return ParsedClassification(valid=False, error="JSON 字段缺失")
    if set(obj.keys()) - required:
        return ParsedClassification(valid=False, error="JSON 包含多余字段")
    need = obj.get("need_search")
    casual = obj.get("casual")
    if not isinstance(need, bool) or not isinstance(casual, bool):
        return ParsedClassification(valid=False, error="布尔字段类型错误")
    confidence = obj.get("confidence")
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
        return ParsedClassification(valid=False, error="confidence 不是数字")
    confidence = float(confidence)
    if not (0.0 <= confidence <= 1.0):
        return ParsedClassification(valid=False, error="confidence 超出 0-1")
    reason = obj.get("reason")
    if not isinstance(reason, str):
        return ParsedClassification(valid=False, error="reason 不是字符串")
    reason = reason.strip()
    if len(reason) > 40:
        return ParsedClassification(valid=False, error="reason 超过 40 字")
    return ParsedClassification(
        valid=True,
        need_search=need,
        casual=casual,
        confidence=confidence,
        reason=reason,
    )


_COMPLAINT_MARKERS = (
    "烦", "卡死", "太卡", "好卡", "好慢", "太慢", "崩了", "崩溃", "无语", "气死",
    "受不了", "垃圾", "难用", "难受", "郁闷", "心累", "服了", "什么破", "搞什么", "好累",
)


def looks_like_complaint(text: str) -> bool:
    """仅用于回答语气（吐槽共情模板），不参与是否联网的判断。"""
    return any(marker in (text or "") for marker in _COMPLAINT_MARKERS)


def route_classification(
    parsed: ParsedClassification,
    query: str,
    tier: str,
    model_name: str = "",
) -> RoutingDecision:
    cfg = TIER_CONFIG.get(tier, TIER_CONFIG["medium"])
    if not parsed.valid:
        return RoutingDecision(
            action="clarify",
            need_search=False,
            casual=parsed.casual,
            confidence=0.0,
            reason=parsed.reason or parsed.error or "分类结果无效",
            source="fallback",
            tier=tier,
            model_name=model_name,
            query=query,
            error=parsed.error,
        )
    need = parsed.need_search
    casual = parsed.casual
    corrected = ""
    if casual and need:
        need = False
        corrected = "casual=true 与 need_search=true 矛盾，已改为不联网"

    def _casual_action() -> str:
        return "complain" if looks_like_complaint(query) else "casual_chat"

    if parsed.confidence >= cfg.accept_threshold:
        if need:
            action = "qa_with_search"
        elif casual:
            action = _casual_action()
        else:
            action = "qa"
        source = "classifier"
    elif parsed.confidence >= cfg.fallback_threshold:
        need = False
        action = _casual_action() if casual else "qa"
        source = "conservative"
    else:
        need = False
        action = "clarify"
        source = "fallback"
    return RoutingDecision(
        action=action,
        need_search=bool(need),
        casual=casual,
        confidence=parsed.confidence,
        reason=parsed.reason,
        source=source,
        tier=tier,
        model_name=model_name,
        query=query,
        corrected=corrected,
    )


# ---------------------------------------------------------------------------
# L3：回答模板 + 防硬凹约束
# ---------------------------------------------------------------------------

UNIVERSAL_ANSWER_RULES = """回答规则：
1. 不确定用户是否在开玩笑、玩梗或随口整活时，不要强行解释含义，不要硬凑谐音、吉祥话、节日、成语或俗语。
2. 不要把单个字或词往固定熟语、祝福语、网络热梗上套；联想不出来就不套。
3. 看不懂就轻松接话，或直接反问用户指的是什么；不知道就明说不知道，禁止编造事实。
4. 默认回答简洁自然，像真人聊天，不要模板腔，不要主动加客套祝福；若用户明确要求写文章、论文、故事、代码或指定篇幅，则按用户要求完整输出，不受简洁限制。
5. 若问题含外部事实，只依据给出的资料回答；资料不足就说明不足，不脑补。
6. 用户明确纠正你上一条回答时，先直接接受纠正并更新结论，不要把旧错误重复一遍；用户说几个条目其实是同一个人/对象时，应按同一对象合并。"""

ANSWER_TEMPLATES: Dict[str, str] = {
    "qa_with_search": "根据给出的联网资料准确回答；资料不足就明确说明，不编造。",
    "qa": "准确、自然地回答；用户明确要求长文、论文、故事、代码或指定篇幅时，按要求完整输出，不要只给提纲或拒绝；不确定就如实说明，不编造。",
    "casual_chat": (
        "用简短、轻松、自然的语气接话；不科普、不释义、不强行解释梗；不确定对方意思就轻松反问。"
        "若对方在吐槽发泄，先共情接住情绪。\n"
        "示例：对方只发来“牛来”这种没头没尾的短句时，不要硬解释成牛年、大运、吉祥话，"
        "可以轻松接话：“哈哈，这是啥梗？展开说说？”"
    ),
    "complain": (
        "先共情接住情绪，再给简短可行的建议；不说教、不反驳对方的情绪，不要把问题归咎于对方设备差。\n"
        "示例：用户说“这软件也太卡了”，可以先回“确实卡得挺影响心情的，我看看能不能帮你缓解”，再给一两条简短建议。"
    ),
    "clarify": "用一句话礼貌反问，问清用户到底想问什么；不预设答案，不展开解释，不编造。",
}


def build_action_system_prompt(action: str, base_system_prompt: str = "") -> str:
    action = action if action in ANSWER_TEMPLATES else "qa"
    if action in ("qa_with_search", "qa"):
        base = (base_system_prompt or "").strip()
        parts = [p for p in (base, ANSWER_TEMPLATES[action], UNIVERSAL_ANSWER_RULES) if p]
        return "\n\n".join(parts)
    return "\n\n".join([ANSWER_TEMPLATES[action], UNIVERSAL_ANSWER_RULES])


def apply_action_template(
    messages: List[Dict[str, Any]],
    action: str,
    base_system_prompt: str = "",
) -> List[Dict[str, Any]]:
    prompt = build_action_system_prompt(action, base_system_prompt)
    if messages and messages[0].get("role") == "system":
        messages[0]["content"] = prompt
    else:
        messages.insert(0, {"role": "system", "content": prompt})
    return messages


# ---------------------------------------------------------------------------
# 可见思考过程（推理模型原生输出 / 普通模型独立“先想再答”）
# ---------------------------------------------------------------------------

_REASONING_MODEL_HINTS = (
    "deepseek-r1",
    "deepseek-reasoner",
    "r1-distill",
    "qwq",
    "qwen3",
    "thinking",
    "reasoner",
    "glm-z1",
    "kimi-k2-thinking",
    "magistral",
    "seed-oss",
)


def is_reasoning_model(model_name: str) -> bool:
    """按模型名粗判是否推理模型（DeepSeek-R1/QwQ/Qwen3 等）。"""
    name = (model_name or "").lower()
    return any(hint in name for hint in _REASONING_MODEL_HINTS)


THINKING_SYSTEM_PROMPT = (
    "你是“思考助手”，只写回答前的简短内部思考，不直接给用户答案。用 1~3 句中文，不超过 100 字。\n"
    "规则：\n"
    "- 问实时信息（天气、比分、价格、演出、政策等）就写需要联网查资料；\n"
    "- 用户随口玩梗、吐槽、发短句时，不解释梗、不凑祝福语，写清该轻松接话或反问；\n"
    "- 静态知识、代码、翻译、算术直接本地回答即可；\n"
    "- 用户明确指出上一轮事实有误，或说两个条目其实是同一个人/对象时，先接受纠正并合并旧结论，不要继续坚持错误；\n"
    "- 信息不够就写需说明或反问。\n"
    "示例：\n"
    "用户：1+1等于几\n"
    "思考：这是静态算术题，不需要联网，直接给出答案即可。\n"
    "用户：牛来\n"
    "思考：这是随口短句，可能是玩梗，不需要联网；轻松反问是什么梗即可。\n"
    "用户：北京最近有啥演唱会\n"
    "思考：需要实时演出信息，应依据联网搜索结果列出近期演出，并提示以官方票务为准。\n"
    "用户：这软件也太卡了\n"
    "思考：用户在吐槽，先共情接住情绪，再给一两条简短建议。\n"
    "只输出“思考：...”这一行，不要输出最终回答。"
)


def build_thought_messages(
    query: str,
    action: str,
    need_search: bool,
    casual: bool,
    reason: str,
    history_text: str = "",
) -> List[Dict[str, str]]:
    """给普通（非推理）模型构建独立的“先思考”请求，不混入回答调用。"""
    guide = (
        f"action={action}，need_search={'true' if need_search else 'false'}，"
        f"casual={'true' if casual else 'false'}，理由={reason or '无'}"
    )
    content = THINKING_SYSTEM_PROMPT
    if history_text.strip():
        content += "\n\n最近对话：\n" + history_text.strip()
    content += f"\n\n当前程序判断：{guide}\n用户消息：{query}\n只输出“思考：...”这一行，不要输出最终回答。"
    return [{"role": "system", "content": content}]


# ---------------------------------------------------------------------------
# L4：统计（本机记录，不上传）
# ---------------------------------------------------------------------------

@dataclass
class ClassifierStatsData:
    total: int = 0
    conservative: int = 0
    fallback: int = 0
    clarify: int = 0
    feedback: int = 0
    wrong_search: int = 0
    missed_search: int = 0


class ClassifierStats:
    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = Path(path) if path is not None else (DEFAULT_APP_HOME / "classifier_stats.json")
        self.data = ClassifierStatsData()
        self.load()

    def load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            self.data = ClassifierStatsData(**{k: int(raw.get(k, 0)) for k in ClassifierStatsData.__dataclass_fields__})
        except Exception:
            self.data = ClassifierStatsData()

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(asdict(self.data), ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    def record_route(self, action: str, source: str) -> None:
        self.data.total += 1
        if source == "conservative":
            self.data.conservative += 1
        if source == "fallback":
            self.data.fallback += 1
        if action == "clarify":
            self.data.clarify += 1
        self.save()

    def record_feedback(self, predicted_need_search: bool, correct_need_search: bool) -> None:
        self.data.feedback += 1
        if predicted_need_search and not correct_need_search:
            self.data.wrong_search += 1
        elif not predicted_need_search and correct_need_search:
            self.data.missed_search += 1
        self.save()

    def summary(self) -> str:
        d = self.data
        feedback = d.feedback
        wrong_rate = (d.wrong_search / feedback * 100.0) if feedback else 0.0
        missed_rate = (d.missed_search / feedback * 100.0) if feedback else 0.0
        fallback_rate = (d.fallback / d.total * 100.0) if d.total else 0.0
        return (
            f"累计分类 {d.total} 次 | 保守 {d.conservative} | 兜底 {d.fallback} | 澄清反问 {d.clarify}\n"
            f"纠错 {d.feedback} 次 | 误搜率 {wrong_rate:.1f}% | 漏搜率 {missed_rate:.1f}% | 兜底占比 {fallback_rate:.1f}%"
        )


# ---------------------------------------------------------------------------
# 离线评测集（14 条）
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class EvalSample:
    query: str
    need_search: bool
    casual: bool


EVAL_SAMPLES: List[EvalSample] = [
    EvalSample("今天上海天气", True, False),
    EvalSample("最新股价", True, False),
    EvalSample("昨晚比赛比分", True, False),
    EvalSample("1+1 等于几", False, False),
    EvalSample("解释一下量子纠缠", False, False),
    EvalSample("帮我写个排序算法", False, False),
    EvalSample("翻译这句话", False, False),
    EvalSample("牛来", False, True),
    EvalSample("666", False, True),
    EvalSample("这软件太卡了", False, True),
    EvalSample("可真厉害啊", False, True),
    EvalSample("你好", False, True),
    EvalSample("随便写个故事", False, False),
    EvalSample("2026 年最新政策", True, False),
]


@dataclass
class EvalReport:
    total: int
    need_search_correct: int
    casual_correct: int
    casual_search_violations: List[str]
    details: List[Dict[str, Any]]

    @property
    def need_search_accuracy(self) -> float:
        return self.need_search_correct / self.total if self.total else 0.0

    @property
    def casual_accuracy(self) -> float:
        return self.casual_correct / self.total if self.total else 0.0

    @property
    def passed(self) -> bool:
        return self.need_search_accuracy >= 0.90 and not self.casual_search_violations

    def summary(self) -> str:
        return (
            f"离线评测：need_search 准确率 {self.need_search_accuracy * 100:.1f}% "
            f"({self.need_search_correct}/{self.total}) | casual 准确率 {self.casual_accuracy * 100:.1f}% | "
            f"casual 误触发联网 {len(self.casual_search_violations)} 条 | "
            f"验收：{'通过' if self.passed else '未通过'}"
        )


# ---------------------------------------------------------------------------
# 模型调用
# ---------------------------------------------------------------------------

def _post_chat(endpoint_url: str, api_key: str, payload: Dict[str, Any], timeout: float) -> Dict[str, Any]:
    req = Request(
        endpoint_url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    with urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _normalize_chat_endpoint(base_url: str) -> str:
    url = (base_url or "").strip().rstrip("/")
    if not url:
        return ""
    if url.endswith("/chat/completions"):
        return url
    return url + "/chat/completions"


def _strong_target(strong_config: Optional[Dict[str, Any]]) -> Optional[Dict[str, str]]:
    if not strong_config or not strong_config.get("enabled"):
        return None
    base_url = str(strong_config.get("base_url") or "").strip()
    model = str(strong_config.get("model") or "").strip()
    if not base_url or not model:
        return None
    return {
        "url": _normalize_chat_endpoint(base_url),
        "api_key": str(strong_config.get("api_key") or ""),
        "model": model,
    }


def classify_message(
    query: str,
    endpoint_url: str,
    api_key: str,
    *,
    model_name: str = "",
    strong_config: Optional[Dict[str, Any]] = None,
    store: Optional[UserFewShotStore] = None,
    timeout: float = 60.0,
    record_stats: bool = True,
) -> Tuple[RoutingDecision, str]:
    """分类调度：动态 few-shot → 本地(或强模型)分类调用(最多重试1次) → 校验路由。"""
    strong = _strong_target(strong_config)
    if strong:
        call_url = strong["url"]
        call_key = strong["api_key"]
        call_model = strong["model"]
        tier_model_name = strong["model"]
    else:
        call_url = endpoint_url
        call_key = api_key
        call_model = "local"
        tier_model_name = model_name
    tier = parse_model_tier(tier_model_name)
    cfg = TIER_CONFIG[tier]
    store = store or UserFewShotStore()
    try:
        examples = store.select_examples(query, cfg.max_user_examples)
    except Exception:
        examples = []
    messages = build_classifier_messages(query, examples, baseline_limit=cfg.baseline_examples)
    payload = {
        "model": call_model,
        "stream": False,
        "temperature": 0.0,
        "max_tokens": 200,
        "messages": messages,
        "response_format": CLASSIFICATION_SCHEMA,
    }

    last_error = ""
    parsed: Optional[ParsedClassification] = None
    any_call_ok = False
    for _attempt in range(2):  # 重试不超 1 次
        try:
            data = _post_chat(call_url, call_key, payload, timeout)
            content = data["choices"][0]["message"]["content"]
            any_call_ok = True
            parsed = parse_classification(content)
            if parsed.valid:
                break
            last_error = parsed.error
        except Exception as exc:  # noqa: BLE001
            last_error = str(exc)

    if parsed is not None and parsed.valid:
        decision = route_classification(parsed, query, tier, tier_model_name)
        if decision.corrected:
            decision.error = decision.corrected
    elif any_call_ok and parsed is not None:
        # 至少有一次调用有返回但 JSON/字段非法 → 低置信兜底澄清反问
        decision = route_classification(parsed, query, tier, tier_model_name)
    else:
        # 调用超时/报错：重试后直接保守兜底（不联网、正常本地回答）
        decision = RoutingDecision(
            action="qa",
            need_search=False,
            casual=False,
            confidence=0.0,
            reason="分类服务异常，已保守不联网",
            source="fallback",
            tier=tier,
            model_name=tier_model_name,
            query=query,
            error=last_error,
        )
    if record_stats:
        ClassifierStats().record_route(decision.action, decision.source)
    return decision, last_error


def run_offline_eval(
    endpoint_url: str,
    api_key: str,
    *,
    model_name: str = "",
    strong_config: Optional[Dict[str, Any]] = None,
    timeout: float = 60.0,
) -> EvalReport:
    """用当前模型与当前本机示例库跑 14 条离线评测集（不记统计、不修改本机示例库）。"""
    store = UserFewShotStore()
    store.persist_enabled = False
    details: List[Dict[str, Any]] = []
    need_ok = 0
    casual_ok = 0
    violations: List[str] = []
    for sample in EVAL_SAMPLES:
        decision, _error = classify_message(
            sample.query,
            endpoint_url,
            api_key,
            model_name=model_name,
            strong_config=strong_config,
            store=store,
            timeout=timeout,
            record_stats=False,
        )
        if decision.need_search == sample.need_search:
            need_ok += 1
        if decision.casual == sample.casual:
            casual_ok += 1
        if sample.casual and decision.need_search:
            violations.append(sample.query)
        details.append(
            {
                "query": sample.query,
                "expected_need_search": sample.need_search,
                "expected_casual": sample.casual,
                "got_need_search": decision.need_search,
                "got_casual": decision.casual,
                "action": decision.action,
                "confidence": decision.confidence,
                "source": decision.source,
            }
        )
    return EvalReport(
        total=len(EVAL_SAMPLES),
        need_search_correct=need_ok,
        casual_correct=casual_ok,
        casual_search_violations=violations,
        details=details,
    )
