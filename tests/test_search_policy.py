"""扩大的搜索需求判别库与任务词清洗规则测试。"""

from __future__ import annotations

import unittest

from perchlm.core.search_plan import plan_search
from perchlm.core.search_rules import analyze_search_need, clean_search_query, context_needs_previous
from perchlm.core.websearch import looks_like_factual_query


class TestSearchPolicyLibrary(unittest.TestCase):
    def test_expanded_online_categories(self) -> None:
        cases = [
            "今天北京天气怎么样",
            "2026 北京演唱会有哪些",
            "上海到北京高铁时刻表",
            "最新的个人所得税政策是什么",
            "布洛芬的副作用有哪些",
            "苹果最新手机售价多少",
            "今天股市行情",
            "NBA今天比赛结果",
            "故宫开放时间和门票预约",
            "某某大学2026录取分数线",
            "天安门广场预约官网地址",
            "中央气象台最新预警",
        ]
        for query in cases:
            with self.subTest(query=query):
                plan = plan_search(query)
                self.assertFalse(plan.local_only, query)
                self.assertTrue(looks_like_factual_query(query), query)
                self.assertTrue(analyze_search_need(query).online, query)

    def test_local_exemptions_and_explicit_local(self) -> None:
        cases = [
            "你好",
            "你现在能联网吗",
            "帮我写一段 Python 排序",
            "翻译 I love you",
            "1+1等于几",
            "今天的日期是",
            "帮我写一首关于月亮的诗",
            "润色一下这段话：今天天气很好",
            "只根据我给的材料总结一下，不要联网",
            "不要搜索，凭你的知识介绍一下王玉栋",
            "根据上文内容，帮我整理成三点",
        ]
        for query in cases:
            with self.subTest(query=query):
                plan = plan_search(query)
                self.assertTrue(plan.local_only, query)
                self.assertFalse(looks_like_factual_query(query), query)

    def test_research_writing_override_and_clean_query(self) -> None:
        query = (
            "给我写一篇关于人类是否应该回应外星信号 一个查资料 一个写文章 "
            "要2000字 word版 检查2000字足够了再交付给我"
        )
        plan = plan_search(query)
        self.assertEqual(plan.intent, "writing")
        self.assertTrue(plan.need_search)
        self.assertFalse(plan.local_only)
        self.assertTrue(plan.explicit_search is False or plan.local_only is False)
        self.assertEqual(plan.search_query, "人类是否应该回应外星信号")
        self.assertEqual(plan.subject, "人类是否应该回应外星信号")
        self.assertTrue(looks_like_factual_query(query))
        # 没有研究/观点信号的“写论文 1000字”仍是本地写作。
        simple = plan_search("写一篇论文 生命 1000字")
        self.assertEqual(simple.intent, "writing")
        self.assertTrue(simple.local_only)
        self.assertFalse(simple.need_search)

    def test_clean_query_task_words(self) -> None:
        self.assertEqual(
            clean_search_query("给我写一篇关于人类是否应该回应外星信号 一个查资料 一个写文章 要2000字 word版 检查2000字足够了再交付给我"),
            "人类是否应该回应外星信号",
        )
        self.assertEqual(clean_search_query("帮我查一下最新的2026北京演唱会信息并整理成报告"), "2026北京演唱会")
        self.assertEqual(clean_search_query("收集北京演唱会信息 做一个报表"), "北京演唱会")
        self.assertEqual(clean_search_query("总结北京演唱会信息 子模型查东西 主模型总结 然后"), "北京演唱会")
        self.assertEqual(clean_search_query("全国 演唱会 2026 时间表"), "全国 演唱会 2026 时间表")

    def test_new_topic_does_not_inherit_previous_requirements(self) -> None:
        self.assertFalse(context_needs_previous("总结一下北京演唱会的情况 做成word"))
        self.assertFalse(context_needs_previous("今天北京天气怎么样"))
        self.assertTrue(context_needs_previous("重写一篇"))
        self.assertTrue(context_needs_previous("写上面我给出的那个议题"))
        self.assertTrue(context_needs_previous("继续上面的讨论"))
        self.assertEqual(clean_search_query("总结一下北京演唱会的情况 做成word"), "北京演唱会")


if __name__ == "__main__":
    unittest.main()
