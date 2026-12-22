"""检索判别规则库：任务词清洗 + 联网 / 本地需求判断。

集中维护，方便继续加词；search_plan、websearch、local_team 都从
这里读取规则，避免“改了一处、别处仍误判”。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Sequence, Tuple


# ---------------------------------------------------------------------------
# 1. 搜索词清洗：把“给我写一篇……检查以后给我”之类的任务指令拿掉
# ---------------------------------------------------------------------------
TASK_FILLER_WORDS: Tuple[str, ...] = (
    # 礼貌/请求
    "请帮我", "麻烦你", "你帮我", "拜托", "能不能", "能否", "请问", "帮我", "帮忙",
    "给我", "为我", "替我", "麻烦", "请你", "请", "我要的", "我要", "我想", "想请",
    "不是这种",
    "想要", "我希望", "希望", "需要", "麻烦给我",
    # 任务动作
    "查一下", "查询一下", "查询", "搜索一下", "搜索", "搜一下", "搜一搜", "搜", "查查",
    "百度一下", "谷歌一下", "网上查", "查资料", "查信息", "查东西", "找资料", "搜资料",
    "联网", "上网", "调研", "研究", "分析", "整理", "收集", "搜集", "最新",
    "汇总", "总结", "整理成", "汇总成", "写成", "改写", "重写", "润色", "修改", "补充",
    "完善", "检查", "核对", "审阅", "复核", "校对", "撰写", "起草", "创作", "生成",
    "继续", "再写", "扩写", "缩写", "沿用", "按照", "依据", "讨论", "话题",
    "制作", "输出", "做一下", "做一份", "做一篇", "做一个", "做成", "写一份", "写一篇",
    "写一个", "写个", "写篇", "写文章", "写一篇文章", "一篇文章", "写一段", "写一首",
    "写一下", "写上面", "输出为", "整理为", "变成", "要有", "具有", "包含", "包括", "附带",
    # 协作/角色/分工
    "你们自己分工", "自己分工", "自由分工", "分工协作", "分工", "自由", "协作", "合作", "各自", "分配",
    "你们两个", "你们俩", "你们", "我们", "自己", "子智能体", "子模型", "主智能体",
    "主模型", "通用助手", "资料检索员", "复核员",
    # 连接词/泛化词
    "然后", "最后", "接着", "同时", "并且", "并", "另外", "还有", "以及", "针对", "对于",
    "关于", "有关", "其中", "一下", "一些", "某个", "这个", "那个", "上面", "上面我给出",
    "一个", "一份", "一篇", "一种", "两个",
    "给我个", "给我一份", "给我一篇", "帮我个", "帮我写", "帮我做", "帮忙写", "帮忙做",
    "给我", "帮我", "帮忙",
    "我给出的", "我给出", "给出的", "那个议题", "议题", "观点", "内容", "情况", "信息",
    "资料", "东西", "方面", "相关情况", "相关", "所有", "全部",
    # 输出/格式/评价要求
    "word版", "Word版", "Word", "word", "docx", "DOCX", "文档", "报告", "报表", "总结",
    "方案", "文章", "作文", "论文", "综述", "PPT", "ppt", "幻灯片", "演示文稿", "课件",
    "markdown", "Markdown", "txt", "TXT", "输出格式", "格式要求", "格式",
    "详细", "详细一点", "详细一些", "简洁", "简明", "完整", "准确", "真实", "客观",
    "专业", "通俗", "易懂", "不少于", "至少", "不超过", "左右", "字以上", "字数",
    "支持", "必须", "一定要", "务必", "千万", "确保", "保证", "达到", "满足", "符合", "检查以后",
    "检查以后给我", "足够了", "再交付", "再交付给我", "交付", "足够", "还要", "还要检查",
    "给我检查", "检查后", "以后给我",
    # 格式：时间/数量约束由正则另行处理
    "的", "了", "呢", "啊", "吧", "吗", "呀", "哦", "嘛",
)

_TASK_FILLER_SORTED = tuple(sorted(set(TASK_FILLER_WORDS), key=len, reverse=True))


def clean_search_query(text: str) -> str:
    """去掉任务/协作/格式词，保留搜索要用的关键词。"""
    q = (text or "").strip()
    if not q:
        return ""
    q = re.sub(r"\d+\s*(?:字|页|行|分钟|秒)", " ", q)
    q = re.sub(r"(?:不|至|少)\s*于\s*\d+\s*字", " ", q)
    for word in _TASK_FILLER_SORTED:
        if word:
            q = q.replace(word, " ")
    # “给我个报告”去掉“报告/给我”后会残留孤立量词“个”；只清理独立成词的，
    # 不碰“个性化/个人/两个”等词内部的字。
    q = re.sub(r"(?<!\S)个(?!\S)", " ", q)
    q = re.sub(r"(?<!\S)要(?!\S)", " ", q)
    q = re.sub(r"(?<!\S)(?:写|做|查|搜|找|看)(?!\S)", " ", q)
    q = re.sub(r"[，,。.!！?？、；;：:]+", " ", q)
    q = re.sub(r"^\s*(?:做|写|查|搜|看|找|弄|来|去|再|先|把|将|对|向)\s*", "", q)
    # 清洗后残留的孤立要求词（如“要2000字”去掉数字后剩下的“要”）不能混进主题/搜索词。
    q = re.sub(r"(?:^|\s)(?:要|需|需要|不要|不用|别|关于)(?=\s|$)", " ", q)
    # 只删独立成词的连词；词首/词中的“和、与、及”是词的一部分（和平、和谐、与自然……），不能删。
    q = re.sub(r"(?<!\S)(?:和|与|及)(?!\S)", " ", q)
    # 字数上限/约数要求去掉数字后的残留（“控制在 以内”“最多写”“左右”等）不能混进主题/搜索词。
    q = re.sub(
        r"(?<!\S)以?(?:控制在|不超过|不得超过|不要超过|别超过|不能超过|不高于|最多|至多|大约|大概|上限|封顶|"
        r"以内|以下|之内|左右|上下|约)(?:写|有|到|为|在)?(?!\S)",
        " ",
        q,
    )
    q = re.sub(r"\s+", " ", q).strip()
    q = re.sub(r"^(?:要|需|需要)\s+", "", q)
    q = re.sub(r"\s+(?:要|需|需要)$", "", q)
    # 长任务里剩下的最长连续片段通常就是主题（如“人类是否应该回应外星信号”）。
    if len(q) > 40:
        chunks = [part for part in re.split(r"\s+", q) if part]
        if chunks:
            q = max(chunks, key=len)
    q = re.sub(r"^全国(?:\s*演唱会|\s+演唱会)", r"全国 演唱会", q)
    return q.strip(" ，,。.!！?？;；:：")


# ---------------------------------------------------------------------------
# 2. 联网 / 本地需求判别
# ---------------------------------------------------------------------------
ONLINE_CUE_GROUPS: Dict[str, Tuple[str, ...]] = {
    "weather": (
        "天气", "气温", "下雨", "下雪", "降温", "升温", "温度", "预报", "空气质量", "雾霾",
        "台风", "暴雨", "暴雪", "寒潮", "风向", "湿度", "紫外线", "降雨", "降雪", "大风",
    ),
    "events": (
        "演唱会", "音乐节", "演出", "话剧", "舞台剧", "展览", "展会", "漫展", "电影节",
        "发布会", "讲座", "论坛", "峰会", "比赛", "赛事", "开放日", "活动", "开票", "预售",
        "抢票", "售票", "巡演", "上映", "排片", "演出时间", "场馆", "节目单",
    ),
    "schedules": (
        "时间表", "排期", "日程", "赛程", "开放时间", "营业时间", "闭馆时间", "航班",
        "车次", "航班时刻", "列车时刻", "高铁", "动车", "公交", "地铁", "限行", "预约",
        "门票", "入场", "检票", "发车", "时刻表", "路线",
    ),
    "prices": (
        "多少钱", "价格", "售价", "报价", "股价", "行情", "费用", "学费", "票价",
        "汇率", "油价", "金价", "房价", "税率", "利率", "贷款", "公积金",
    ),
    "finance": (
        "GDP", "市值", "营收", "融资", "财报", "利率", "存款", "贷款", "基金", "股票",
        "债券", "税率", "社保", "公积金", "汇率", "经济数据", "通货膨胀", "CPI", "PPI",
    ),
    "sports": (
        "比分", "赛程", "比赛结果", "谁赢了", "战况", "赛事", "NBA", "CBA", "中超",
        "世界杯", "奥运", "金牌", "冠军", "积分榜", "排名", "战绩", "球员", "球队",
    ),
    "news": (
        "新闻", "最新消息", "最新动态", "通告", "通报", "发生了什么", "发布会", "官方公告",
        "今日头条", "快讯", "实时", "最新进展", "最新", "近日",
    ),
    "policy": (
        "政策", "法规", "条例", "规定", "办法", "通知", "公告", "法律", "标准", "文件",
        "政府", "国务院", "部委", "新规", "指导意见", "管理办法", "实施细则",
    ),
    "health": (
        "症状", "药物", "药品", "治疗", "医院", "医生", "挂号", "医保", "疫苗", "体检",
        "感冒", "发烧", "用药", "副作用", "吃什么药", "剂量", "手术", "康复", "疾病",
    ),
    "travel": (
        "景点", "门票", "地址", "电话", "官网", "交通", "路线", "酒店", "机票", "火车",
        "高铁", "开放时间", "门票价格", "旅游", "自由行", "攻略", "景区", "航班", "签证",
    ),
    "education": (
        "大学", "学校", "专业", "录取", "分数线", "招生", "报名", "学费", "排名", "考试",
        "成绩", "课程", "学校地址", "校长", "教师", "考研", "高考", "中考",
    ),
    "people_org": (
        "校长", "院长", "董事长", "创始人", "主教练", "总经理", "负责人", "市长", "书记",
        "主席", "总统", "CEO", "作者", "导演", "演员", "歌手", "球员", "公司", "集团",
        "医院", "协会", "机构", "成立时间", "成立年份", "创办", "创建", "创立",
    ),
    "tech_product": (
        "上市", "发布", "版本", "型号", "配置", "参数", "评测", "对比", "官网", "下载",
        "兼容", "支持", "系统", "软件", "硬件", "显卡", "手机", "电脑", "服务器", "API",
        "发布时间",
    ),
    "general_reference": (
        "百科", "资料", "简介", "个人资料", "背景", "经历", "简历", "历史", "介绍",
        "出生", "生日", "年龄", "学历", "毕业", "职业", "职位",
    ),
    "factual_question": (
        "是谁", "谁是", "叫什么", "哪里", "在哪", "什么时候", "哪年", "哪一年", "多少",
        "几个", "原因", "为什么", "是否", "有没有", "真的吗", "什么", "如何", "怎么",
        "是谁", "谁", "几号", "多久", "多远", "多大", "最高", "最低", "排名", "第一",
    ),
}

LOCAL_CUE_PATTERNS: Dict[str, re.Pattern] = {
    "greeting": re.compile(r"^(你好|嗨|哈喽|在吗|早|晚上好|谢谢|好的|行|可以|嗯|哦|哈哈|666)[!！。.？?~～]*$"),
    "meta": re.compile(r"你(?:现在)?(?:能|会|可以)?(?:联网|上网|搜索|查)|你是谁|你叫什么|你是什么模型|你怎么用|你怎么工作"),
    "code": re.compile(
        r"(?:写|编|实现|调试|改|重构).{0,12}(?:代码|程序|函数|算法|排序|脚本)|"
        r"(?:代码|程序|函数|算法|排序|脚本).{0,8}(?:怎么写|报错|调试)|报错|Traceback|异常栈",
        re.I,
    ),
    "translation": re.compile(r"翻译|translate", re.I),
    "math": re.compile(r"^\s*[\d\s+\-*/().=^%×÷]+\s*$|等于几|等于多少|算一下|计算.{0,12}(?:多少|结果|等于)"),
    "date": re.compile(r"现在的?(?:日期|时间)|今天的?日期|日期是|今天几号|今天星期几|现在几点|今天是几月几号"),
    "pure_writing": re.compile(r"(?:写|创作|起草).{0,12}(?:诗|诗歌|歌词|故事|祝福语|祝福词|口号|标语|文案|段子|剧本|演讲稿|致辞)"),
    "rewrite": re.compile(r"润色|改写|扩写|缩写|总结上面|总结这段|概括这段|概括上面|提炼要点|改写一下|根据上文总结"),
}

LOCAL_CATEGORY_NAMES: Tuple[str, ...] = (
    "greeting", "meta", "code", "translation", "math", "date", "pure_writing", "rewrite",
)

WRITING_RE = re.compile(r"(?:写|撰写|起草|创作|生成|做)[^。！？\n]{0,60}(?:文章|作文|论文|报告|综述|总结|演讲稿|方案)|(?:文章|作文|论文|综述)")
WRITING_RESEARCH_CUES = re.compile(
    r"观点|论点|论据|议题|论证|研究|调研|资料|证据|引用|参考文献|来源|案例|数据|统计|"
    r"文献|综述|背景|现状|趋势|分析|对比|调查|不少于|至少\s*\d+\s*字|\d+\s*字以上"
)
EXPLICIT_LOCAL_RE = re.compile(
    r"不要联网|不用联网|别联网|不要搜索|不用搜索|别搜|不要查|不用查|不要上网|不上网|"
    r"离线回答|凭你自己的?知识|只根据(?:上文|上面的|我给的?|以下|这段)|根据(?:上文|上面的|我给的?|以下|这段)|"
    r"只凭上下文|基于上述|基于以下|仅根据|不使用外部|不查资料|不要用外部"
)
EXPLICIT_SEARCH_RE = re.compile(
    r"联网|上网|搜索|搜一下|搜一搜|查一下|查询|查询一下|帮我查|帮我搜|百度一下|网上查|"
    r"谷歌一下|联网查|在线查|最新消息|最新进展|实时"
)

CONTEXT_REFERENCE_RE = re.compile(
    r"上面|上文|上述|前面|刚才|之前|此前|上一|上一条|那个|这个|该议题|继续|接着|"
    r"重写|改写|再写|续写|沿用|按照|根据上文|根据上述|同一个|同样"
)


@dataclass
class SearchNeedDecision:
    online: bool = False
    local_only: bool = False
    research_writing: bool = False
    explicit_search: bool = False
    explicit_local: bool = False
    categories: Tuple[str, ...] = ()
    local_categories: Tuple[str, ...] = ()
    reason: str = ""


def _cue_categories(text: str) -> Tuple[str, ...]:
    q = (text or "").lower()
    found: List[str] = []
    for name, terms in ONLINE_CUE_GROUPS.items():
        if any(term.lower() in q for term in terms):
            found.append(name)
    return tuple(found)


def analyze_search_need(query: str) -> SearchNeedDecision:
    """分析是否需要联网，以及是否属于明确本地任务。"""
    q = (query or "").strip()
    dec = SearchNeedDecision()
    if not q:
        dec.local_only = True
        return dec
    dec.explicit_local = bool(EXPLICIT_LOCAL_RE.search(q))
    dec.explicit_search = bool(EXPLICIT_SEARCH_RE.search(q))
    dec.local_categories = tuple(
        name for name, pattern in LOCAL_CUE_PATTERNS.items() if pattern.search(q)
    )
    dec.categories = _cue_categories(q)
    dec.research_writing = bool(WRITING_RE.search(q) and WRITING_RESEARCH_CUES.search(q))

    # 明确要求不要联网时，尊重用户，除非用户同时要求联网（由上层 explicit 优先处理）。
    if dec.explicit_local:
        dec.local_only = True
        dec.reason = "用户明确要求不联网/只依据给定资料"
        return dec

    if "greeting" in dec.local_categories or "meta" in dec.local_categories:
        dec.local_only = True
        dec.reason = "问候或关于助手的本地问题"
        return dec

    if not dec.explicit_search:
        # 纯写作 / 改写 / 代码 / 翻译 / 算术 / 日期等本地任务不因随口提到“学校/公司”就联网。
        if dec.research_writing:
            dec.online = True
            dec.local_only = False
            dec.reason = "需要资料的观点型/研究型写作"
            return dec
        if WRITING_RE.search(q) and "rewrite" not in dec.local_categories:
            dec.local_only = True
            dec.reason = "纯写作任务（未要求外部资料）"
            return dec
        if any(name in dec.local_categories for name in ("code", "translation", "math", "date", "pure_writing", "rewrite")):
            dec.local_only = True
            dec.reason = "本地任务：" + "、".join(c for c in dec.local_categories if c != "greeting")
            return dec

    if dec.explicit_search:
        dec.online = True
        dec.local_only = False
        dec.reason = "用户明确要求联网/搜索最新或外部信息"
        return dec

    if dec.categories:
        dec.online = True
        dec.local_only = False
        dec.reason = "命中外部事实类别：" + "、".join(dec.categories)
        return dec

    return dec


def context_needs_previous(query: str) -> bool:
    """当前句是否明确在延续上文（而不是换了新问题）。"""
    q = (query or "").strip()
    if not q or not CONTEXT_REFERENCE_RE.search(q):
        return False
    # 当前句自己有明确主题时不带旧问题的标准；只有“重写一篇/继续上面那个议题”才继承。
    return len(clean_search_query(q)) <= 8
