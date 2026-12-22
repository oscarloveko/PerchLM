"""结构化检索计划：意图识别、槽位抽取、检索词生成和结果相关性过滤。

这里刻意保持确定性规则，不额外增加一次本地模型调用：
- 小模型生成的检索词不稳定，而且多一次调用会明显拖慢首字延迟；
- 分类器仍负责 need_search/casual 判断，本模块负责“到底搜什么”和“结果能不能用”。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import List, Sequence

from .websearch import WebSearchResult, normalize_search_query
from .search_rules import analyze_search_need, clean_search_query


@dataclass
class SearchPlan:
    query: str
    search_query: str
    intent: str
    subject: str = ""
    attribute: str = ""
    time_expr: str = ""
    qualifier: str = ""
    alternatives: List[str] = field(default_factory=list)
    need_search: bool = False
    local_only: bool = False
    confidence: float = 0.0
    reason: str = ""
    explicit_search: bool = False


_META_RE = re.compile(
    r"你(?:现在)?(?:能|会|可以)?(?:联网|上网|搜索|查)|你是谁|你叫什么|你是什么模型|你怎么用|你怎么工作"
)
_EXPLICIT_SEARCH_RE = re.compile(r"联网搜索|搜索一下|搜一下|查一下|帮我查|帮我搜|查询一下|网上查|百度一下")
_CODE_RE = re.compile(
    r"(?:写|编|实现|调试|改|重构).{0,12}(?:代码|程序|函数|算法|排序|脚本)|"
    r"(?:代码|程序|函数|算法|排序|脚本).{0,8}(?:怎么写|报错|调试)|"
    r"报错|Traceback|异常栈",
    re.I,
)
_TRANSLATE_RE = re.compile(r"翻译|translate", re.I)
_WRITING_RE = re.compile(r"(?:写|撰写|起草)[^。！？\n]{0,60}(?:文章|论文|故事|作文|报告|演讲稿)|论文|作文")
_REWRITE_RE = re.compile(r"润色|改写|扩写|缩写|总结这段|总结上面|概括这段|概括上面|提炼要点|修改这段|改写一下")
_WEATHER_RE = re.compile(r"天气|气温|下雨|下雪|降温|升温|温度|预报|空气质量|雾霾")
_FOUNDING_RE = re.compile(r"成立时间|成立年份|成立日期|什么时候成立|哪年成立|哪一年成立|创办于|创建于|创立于")
_POSITION_RE = re.compile(r"(?:校长|院长|董事长|创始人|主教练|总经理|负责人)(?:是谁|叫什么|是哪位)?")
_PRICE_RE = re.compile(r"多少钱|价格|售价|报价|股价|行情|费用|学费")
_SPORTS_RE = re.compile(r"比分|赛程|比赛结果|谁赢了|战况|赛事|NBA|CBA|中超|世界杯|奥运|金牌|冠军", re.I)
_NEWS_RE = re.compile(r"新闻|最新消息|最新动态|通告|通报|发生了什么|发布会")
_INTRO_RE = re.compile(r"介绍一下|简介|是谁|谁是|什么是|个人资料|资料|背景|经历|百科|生平")
_DATE_RE = re.compile(r"现在的?(?:日期|时间)|今天的?日期|日期是|今天几号|今天星期几|现在几点|今天是几月几号")
_MATH_RE = re.compile(r"^\s*[\d\s+\-*/().=^%×÷]+\s*$|等于几|等于多少|算一下|计算.{0,12}(?:多少|结果|等于)")
_HOWTO_RE = re.compile(r"怎么做|怎么办|如何做|如何|教程|方法|步骤")
_GREETING_RE = re.compile(r"^(你好|嗨|哈喽|在吗|早|晚上好|谢谢|好的|行|可以|嗯|哦|哈哈|666)[!！。.？?~～]*$")

# 常见 AI 产品的开发公司。外部产品比较问题很容易被小模型说错，
# 既强制检索，也在运行时给模型一份短事实对照。
_AI_PRODUCT_PATTERNS = (
    (re.compile(r"chatgpt|(?<![a-z])gpt-?[345](?:\.\d)?(?![a-z])|(?<![a-z])gpt(?![a-z])", re.I), "ChatGPT", "OpenAI"),
    (re.compile(r"(?<![a-z])claude(?![a-z])", re.I), "Claude", "Anthropic"),
    (re.compile(r"(?<![a-z])gemini(?![a-z])", re.I), "Gemini", "Google"),
    (re.compile(r"通义千问|(?<![a-z])qwen(?![a-z])", re.I), "通义千问", "阿里云"),
    (re.compile(r"文心一言|文心"), "文心一言", "百度"),
    (re.compile(r"豆包"), "豆包", "字节跳动"),
    (re.compile(r"deepseek|深度求索", re.I), "DeepSeek", "深度求索"),
    (re.compile(r"(?<![a-z])kimi(?![a-z])|月之暗面", re.I), "Kimi", "月之暗面"),
    (re.compile(r"(?<![a-z])llama(?![a-z])", re.I), "Llama", "Meta"),
    (re.compile(r"智谱清言|智谱|(?<![a-z])chatglm(?![a-z])", re.I), "智谱清言", "智谱AI"),
    (re.compile(r"讯飞星火|星火", re.I), "讯飞星火", "科大讯飞"),
)


def ai_product_mentions(text: str) -> List[tuple[str, str]]:
    """返回文本中提到的 AI 产品及开发公司（按出现顺序去重）。"""
    content = text or ""
    found: List[tuple[str, str]] = []
    seen: set = set()
    for pattern, name, vendor in _AI_PRODUCT_PATTERNS:
        if pattern.search(content) and name not in seen:
            seen.add(name)
            found.append((name, vendor))
    return found


def ai_product_context(text: str) -> str:
    mentions = ai_product_mentions(text)
    if not mentions:
        return ""
    pairs = "；".join(f"{name} 属于 {vendor}" for name, vendor in mentions)
    return (
        f"【已知 AI 产品归属】{pairs}。涉及这些产品时按此为准，"
        "不要混淆 ChatGPT（OpenAI）与 Claude（Anthropic）等产品；"
        "公司归属属于稳定事实，涉及版本、价格、排名仍以联网检索为准。"
    )
_TIME_RE = re.compile(r"今天|明天|昨天|今晚|今早|最近|现在|目前|本周|周末|下周")
_SUBJECT_PREFIX_RE = re.compile(
    r"^\s*(?:请|麻烦|帮我|帮忙|给我)?(?:介绍一下|介绍|讲讲|说说|聊聊|关于|查一下|帮我查|搜索|搜一下|百度一下)\s*"
)
_SUBJECT_SUFFIX_RE = re.compile(
    r"(?:是谁|谁是|是什么|怎么样|如何|的资料|的简介|简介|介绍|吗|呢|啊|吧|[？?。.!！，,]+)+$"
)
_FOUNDING_SUBJECT_RE = re.compile(
    r"(?P<subject>.+?)(?:的)?(?:成立时间|成立年份|成立日期|什么时候成立|哪年成立|哪一年成立|创办于|创建于|创立于)"
)
_FOUNDING_ALT_RE = re.compile(r"(?P<subject>.+?)(?:是)?(?:什么时候|哪年|哪一年)(?:成立|创建的?)?")
_POSITION_SUBJECT_RE = re.compile(
    r"(?P<subject>.+?)(?:的)?(?:校长|院长|董事长|创始人|主教练|总经理|负责人)"
)
_PRICE_SUBJECT_RE = re.compile(r"(?P<subject>.+?)(?:多少钱|价格|售价|报价|股价|行情|费用|学费)")

_INTENT_TERMS = {
    "weather": ("天气", "气温", "预报", "温度", "降雨", "降雪", "降温", "升温", "空气", "雾霾", "湿度", "大风"),
    "founding_time": ("成立", "成立时间", "成立年份", "创立", "创办", "创建"),
    "position": ("校长", "院长", "董事长", "创始人", "主教练", "总经理", "负责人"),
    "price": ("价格", "售价", "报价", "股价", "行情", "多少钱", "费用", "学费"),
    "sports": ("比分", "赛程", "比赛", "球队", "球员", "联赛", "冠军", "金牌", "NBA", "CBA", "中超", "世界杯", "奥运"),
    "news": ("新闻", "最新", "消息", "通告", "通报", "发布", "报道"),
}


def _compact(text: str) -> str:
    return re.sub(r"[\s，。！？、,.!?;；:：()（）\[\]【】\"'“”‘’`*#_\-]+", "", text or "").lower()


def _ngrams(text: str, n: int = 2) -> set:
    if not text:
        return set()
    return {text[i : i + n] for i in range(max(0, len(text) - n + 1))}


def _clean_subject(text: str) -> str:
    text = _SUBJECT_PREFIX_RE.sub("", (text or "").strip())
    text = _SUBJECT_SUFFIX_RE.sub("", text).strip()
    return re.sub(r"\s+", " ", text).strip(" ，。,.!?！？")


def _extract_time(text: str) -> str:
    m = _TIME_RE.search(text or "")
    return m.group(0) if m else ""


def _weather_subject(text: str) -> tuple[str, str]:
    time_expr = _extract_time(text)
    place = re.sub(r"天气|预报|气温|下雨|下雪|降温|升温|温度|空气质量|雾霾", " ", text or "")
    place = _TIME_RE.sub(" ", place)
    place = re.sub(r"这两天|这两天|这几天|这几天|这两|这两|怎么样|如何|请问|帮我|查一下|查查|最新|的|了吗|呢|啊|吧|呀", " ", place)
    place = re.sub(r"\s+", " ", place).strip(" ，。,.!?！？")
    # “北京这两天气”去掉“天气”后只剩“北京这两”，再清一次“这两”。
    place = re.sub(r"这两|这两个", "", place)
    return place, time_expr


def _extract_founding_subject(text: str) -> str:
    for pattern in (_FOUNDING_SUBJECT_RE, _FOUNDING_ALT_RE):
        m = pattern.search(text or "")
        if m:
            subject = m.group("subject").strip()
            if subject:
                return subject
    return ""


def _extract_position_subject(text: str) -> str:
    m = _POSITION_SUBJECT_RE.search(text or "")
    return m.group("subject").strip() if m else ""


def _extract_price_subject(text: str) -> str:
    m = _PRICE_SUBJECT_RE.search(text or "")
    return m.group("subject").strip() if m else ""


def _detect_intent(text: str) -> str:
    q = (text or "").strip()
    if not q:
        return "other"
    if _META_RE.search(q):
        return "meta"
    if _GREETING_RE.match(q):
        return "greeting"
    if _REWRITE_RE.search(q):
        return "rewrite"
    if _WEATHER_RE.search(q):
        return "weather"
    if _FOUNDING_RE.search(q):
        return "founding_time"
    if _POSITION_RE.search(q) and (
        "是谁" in q or "叫什么" in q or "是哪位" in q or "的" in q or q.endswith(("校长", "院长", "董事长", "创始人"))
    ):
        return "position"
    if ai_product_mentions(q) and not (_CODE_RE.search(q) or _TRANSLATE_RE.search(q) or _WRITING_RE.search(q)):
        return "ai_product"
    if _WRITING_RE.search(q):
        return "writing"
    if _INTRO_RE.search(q):
        return "intro"
    if _PRICE_RE.search(q):
        return "price"
    if _SPORTS_RE.search(q):
        return "sports"
    if _NEWS_RE.search(q):
        return "news"
    if _DATE_RE.search(q):
        return "date"
    if _MATH_RE.search(q):
        return "math"
    if _TRANSLATE_RE.search(q):
        return "translation"
    if _CODE_RE.search(q):
        return "code"
    if _HOWTO_RE.search(q):
        return "how_to"
    return "other"


def _search_alternatives(plan: SearchPlan) -> List[str]:
    values: List[str] = []
    if plan.search_query:
        values.append(plan.search_query)
    if plan.subject:
        if plan.intent == "weather":
            values.extend([f"{plan.subject} 天气预报", f"{plan.subject} 今天 天气"])
        elif plan.intent == "founding_time":
            values.extend([f"{plan.subject} 成立年份", f"{plan.subject} 创办时间"])
        elif plan.intent in ("intro", "other", "position"):
            values.extend([f"{plan.subject} 简介", f"{plan.subject} 是谁"])
        elif plan.intent == "price":
            values.extend([f"{plan.subject} 价格", f"{plan.subject} 最新价格"])
        elif plan.intent == "ai_product":
            values.extend([f"{plan.subject} 开发公司", f"{plan.subject} 官网"])
    seen = []
    for value in values:
        value = value.strip()
        if value and value not in seen:
            seen.append(value)
    return seen[:3]


def plan_search(query: str, previous_user_query: str = "") -> SearchPlan:
    """把一句用户话解析成可执行的检索计划。

    - 主语：北京 / 王玉栋 / 漯河国际教育学园
    - 意图：天气 / 成立时间 / 人物介绍 / 价格 / 新闻 …
    - 追问：当前句没有主语时，只从上一条用户问题延续主语。
    """
    q = (query or "").strip()
    previous = (previous_user_query or "").strip()
    intent = _detect_intent(q)
    decision = analyze_search_need(q)
    # 对比/追问句常省略产品名：“你俩谁强”承接上句的 ChatGPT。
    if intent == "other" and previous and ai_product_mentions(previous) and re.search(
        r"谁强|哪个强|哪个好|对比|比较|你俩|两个.*比|那.*呢", q
    ):
        intent = "ai_product"
    explicit = bool(_EXPLICIT_SEARCH_RE.search(q))
    subject = ""
    attribute = ""
    time_expr = ""
    confidence = 0.7
    reason = ""

    if intent == "writing" and decision.research_writing:
        # 观点型/研究型写作需要查资料；纯创作、润色、改写仍按本地任务处理。
        cleaned = clean_search_query(q)
        search_query = cleaned or normalize_search_query(q) or q
        subject = cleaned or q
        attribute = "资料型写作"
        confidence = max(confidence, 0.82)
        reason = "写作需要联网查资料"
    elif intent == "weather":
        subject, time_expr = _weather_subject(q)
        attribute = "天气"
        confidence = 0.93 if subject else 0.65
        reason = "天气查询"
    elif intent == "intro":
        subject = _clean_subject(q)
        attribute = "介绍"
        confidence = 0.86 if subject else 0.5
        reason = "人物/机构介绍"
    elif intent == "founding_time":
        subject = _extract_founding_subject(q)
        attribute = "成立时间"
        confidence = 0.9 if subject else 0.55
        reason = "成立时间"
    elif intent == "position":
        subject = _extract_position_subject(q)
        attribute = "职务"
        confidence = 0.85 if subject else 0.5
        reason = "人物职务"
    elif intent == "price":
        subject = _extract_price_subject(q)
        attribute = "价格"
        confidence = 0.84 if subject else 0.55
        reason = "价格查询"
    elif intent == "ai_product":
        mentions = ai_product_mentions(q) or ai_product_mentions(previous)
        subject = mentions[0][0] if mentions else ""
        attribute = "产品归属"
        confidence = 0.9 if mentions else 0.5
        reason = "AI 产品归属/对比" + ("（延续上句产品）" if mentions and not ai_product_mentions(q) else "")
    elif intent in ("sports", "news"):
        subject = normalize_search_query(q)
        attribute = "赛事" if intent == "sports" else "新闻"
        confidence = 0.78
        reason = "赛事结果" if intent == "sports" else "实时新闻"
    elif intent in ("code", "translation", "writing", "meta", "greeting", "math", "date", "rewrite"):
        confidence = 0.9
        reason = {
            "code": "代码任务",
            "translation": "翻译任务",
            "writing": "写作任务",
            "rewrite": "润色/改写任务",
            "meta": "关于助手的元问题",
            "greeting": "问候闲聊",
            "math": "算术/计算任务",
            "date": "本机日期/时间",
        }.get(intent, "")
    else:
        subject = normalize_search_query(q)
        confidence = 0.6
        reason = "一般事实查询"

    # 没有主语且是明显的追问：只延续上一条用户问题的主语。
    if not subject and previous and intent in ("founding_time", "position"):
        prev_plan = plan_search(previous, "")
        subject = prev_plan.subject
        if subject:
            confidence = max(confidence, 0.78)
            reason = f"{reason}（延续上句主语）"

    full_q = (q or "").strip()
    if intent == "writing" and decision.research_writing:
        search_query = subject or clean_search_query(q) or normalize_search_query(q) or q
    elif intent == "weather":
        parts = [subject, time_expr, "天气"]
        search_query = " ".join(p for p in parts if p).strip()
    elif intent == "ai_product":
        mentions = ai_product_mentions(q) or ai_product_mentions(previous)
        if mentions:
            search_query = " ".join(f"{name} {vendor}" for name, vendor in mentions[:2])
        else:
            search_query = normalize_search_query(q) or q
    elif intent == "founding_time" and subject:
        search_query = f"{subject} 成立时间"
    elif intent == "position" and subject:
        search_query = f"{subject} 校长" if "校长" in q else f"{subject} 职务"
    elif intent == "intro" and subject:
        search_query = subject
    elif intent == "price" and subject:
        search_query = f"{subject} 价格"
    else:
        search_query = normalize_search_query(q) or q

    need_search = intent in (
        "weather", "intro", "founding_time", "position", "price", "sports", "news", "ai_product"
    )
    if intent in ("other", "how_to"):
        need_search = False
    if explicit and intent not in ("meta", "greeting"):
        need_search = True
    if intent in ("code", "translation", "writing", "meta", "greeting", "date", "math", "rewrite"):
        need_search = explicit

    # 默认搜：只有明确属于本地任务的意图才跳过检索。
    local_only = intent in ("greeting", "meta", "code", "translation", "writing", "math", "date", "rewrite")
    if explicit:
        local_only = False
    # 扩大后的需求判别库：观点型写作/外部事件/时刻表/价格等按联网处理；
    # 纯本地任务/明确说“不要联网”则保持本地。
    if decision.explicit_local:
        need_search = False
        local_only = True
        confidence = max(confidence, 0.9)
        reason = "用户明确要求不联网/只依据给定资料"
    elif intent == "writing" and decision.research_writing:
        need_search = True
        local_only = False
    elif intent in ("other", "how_to") and decision.online:
        need_search = True
        local_only = False
        confidence = max(confidence, 0.75)
        reason = decision.reason or "需要外部事实/最新信息"
    elif intent in ("other", "how_to") and decision.local_only:
        local_only = True
        need_search = bool(explicit and decision.explicit_search)

    plan = SearchPlan(
        query=full_q,
        search_query=search_query,
        intent=intent,
        subject=subject,
        attribute=attribute,
        time_expr=time_expr,
        alternatives=[],
        need_search=need_search,
        local_only=local_only,
        confidence=confidence,
        reason=reason,
        explicit_search=explicit,
    )
    plan.alternatives = _search_alternatives(plan)
    return plan


def filter_search_results(plan: SearchPlan, results: Sequence[WebSearchResult]) -> List[WebSearchResult]:
    """只保留与检索计划主语/意图相关的网页结果。

    结果里完全没有主语（如问天气却返回北京百科）或意图关键词的直接过滤掉，
    避免把不相关网页当“参考来源”交给模型。
    """
    if not results:
        return []
    subject = _compact(plan.subject)
    query_terms = _compact(plan.search_query)
    intent_terms = _INTENT_TERMS.get(plan.intent, ())
    kept: List[WebSearchResult] = []

    for result in results:
        text = _compact(f"{result.title} {result.snippet}")
        if not text:
            continue

        if subject:
            if subject in text:
                subject_hit = True
            else:
                overlap = len(_ngrams(subject) & _ngrams(text))
                if plan.intent in ("intro", "founding_time", "position", "other") and len(subject) >= 8:
                    # 长机构/人物名不能用“漯河职业技术学院教师教育学院”这种
                    # 只共享“漯河/教育”的泛页面冒充，要求高覆盖率。
                    subject_hit = overlap / max(1, len(_ngrams(subject))) >= 0.8
                else:
                    subject_hit = overlap >= (2 if len(subject) >= 5 else 1)
        else:
            # 没有主语时至少要求核心词在结果里出现；否则保留原结果，避免把好结果滤空。
            subject_hit = bool(query_terms and (query_terms in text or _ngrams(query_terms) & _ngrams(text)))

        if not subject and not query_terms:
            subject_hit = True

        intent_hit = True
        if intent_terms:
            intent_hit = any(term in text for term in intent_terms)
        if subject_hit and intent_hit:
            kept.append(result)

    return kept[:5]
