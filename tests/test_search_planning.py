import unittest

from perchlm.core.search_plan import (
    ai_product_context,
    filter_search_results,
    plan_search,
)
from perchlm.core.websearch import WebSearchResult


class TestSearchPlanning(unittest.TestCase):
    def test_weather_queries_are_canonicalized(self) -> None:
        plan = plan_search("北京这两天气")
        self.assertEqual(plan.intent, "weather")
        self.assertTrue(plan.need_search)
        self.assertEqual(plan.subject, "北京")
        self.assertEqual(plan.search_query, "北京 天气")

        plan2 = plan_search("北京今天天气")
        self.assertEqual(plan2.search_query, "北京 今天 天气")

    def test_queries_and_followup_subjects(self) -> None:
        intro = plan_search("介绍一下王玉栋")
        self.assertEqual(intro.intent, "intro")
        self.assertEqual(intro.subject, "王玉栋")
        self.assertEqual(intro.search_query, "王玉栋")
        self.assertTrue(intro.need_search)

        follow_up = plan_search("成立时间错了啊", "介绍一下漯河国际教育学园")
        self.assertEqual(follow_up.intent, "founding_time")
        self.assertEqual(follow_up.subject, "漯河国际教育学园")
        self.assertIn("漯河国际教育学园", follow_up.search_query)
        self.assertIn("成立时间", follow_up.search_query)
        self.assertTrue(follow_up.need_search)

    def test_ai_product_vendor_queries_force_search(self) -> None:
        plan = plan_search("chatgpt是openai的吧")
        self.assertEqual(plan.intent, "ai_product")
        self.assertTrue(plan.need_search)
        self.assertIn("OpenAI", plan.search_query)

        compare = plan_search("你跟chatgpt谁强")
        self.assertEqual(compare.intent, "ai_product")
        self.assertTrue(compare.need_search)

        claude = plan_search("Claude是哪家公司开发的")
        self.assertEqual(claude.intent, "ai_product")
        self.assertIn("Anthropic", claude.search_query)

        context = ai_product_context("chatgpt是openai的吧")
        self.assertIn("ChatGPT", context)
        self.assertIn("OpenAI", context)

    def test_non_search_tasks_are_not_forced(self) -> None:
        self.assertFalse(plan_search("你现在能联网吗").need_search)
        self.assertEqual(plan_search("你现在能联网吗").intent, "meta")
        self.assertFalse(plan_search("帮我写一段 Python 排序").need_search)
        self.assertEqual(plan_search("帮我写一段 Python 排序").intent, "code")
        self.assertFalse(plan_search("写一篇论文 生命 1000字").need_search)
        self.assertFalse(plan_search("今天的日期是").need_search)

    def test_local_only_skip_list(self) -> None:
        for text in (
            "你好",
            "帮我写一段 Python 排序",
            "翻译这句话",
            "写一篇论文 生命 1000字",
            "1+1等于几",
            "今天的日期是",
        ):
            self.assertTrue(plan_search(text).local_only, text)
        for text in ("今天北京天气", "ChatGPT是谁开发的", "介绍一下王玉栋"):
            self.assertFalse(plan_search(text).local_only, text)

    def test_relevance_gate_drops_generic_results(self) -> None:
        weather_plan = plan_search("北京这两天气")
        weather_results = [
            WebSearchResult("北京天气预报,北京7天天气预报", "https://example.com/weather", ""),
            WebSearchResult("北京市_百度百科", "https://baike.baidu.com/beijing", ""),
            WebSearchResult("北京_中国政府网", "https://www.beijing.gov.cn", ""),
        ]
        kept = filter_search_results(weather_plan, weather_results)
        self.assertEqual([r.title for r in kept], ["北京天气预报,北京7天天气预报"])

        school_plan = plan_search("介绍一下漯河国际教育学园")
        school_results = [
            WebSearchResult("漯河职业技术学院教师教育学院", "https://example.com/a", ""),
            WebSearchResult("漯河国际教育学园官网", "https://example.com/b", ""),
        ]
        kept = filter_search_results(school_plan, school_results)
        self.assertEqual([r.title for r in kept], ["漯河国际教育学园官网"])

        person_plan = plan_search("介绍一下王玉栋")
        person_results = [
            WebSearchResult("王玉栋(足球运动员)_百度百科", "https://example.com/p", ""),
            WebSearchResult("北京市_百度百科", "https://baike.baidu.com/beijing", ""),
        ]
        kept = filter_search_results(person_plan, person_results)
        self.assertEqual([r.title for r in kept], ["王玉栋(足球运动员)_百度百科"])


if __name__ == "__main__":
    unittest.main()
