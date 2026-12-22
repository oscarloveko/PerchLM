"""第六轮补充：预搜索质量差时自动重试/换词，不把“2026年节假日”这类结果硬塞给模型。"""

from __future__ import annotations

import unittest
from unittest import mock

from perchlm.core.config import AppConfig
from perchlm.core.local_team import run_agent_presearch
from perchlm.core.search_plan import plan_search
from perchlm.core.websearch import WebSearchResult

GOOD1 = WebSearchResult(
    "兹维列夫夺得2026美网男单冠军",
    "https://example.com/a",
    "决赛以3:1战胜谢尔顿，兹维列夫生涯首夺美网男单冠军。",
)
GOOD2 = WebSearchResult(
    "2026美网男单决赛：兹维列夫3-1谢尔顿",
    "https://example.com/b",
    "德国选手兹维列夫以3-1击败谢尔顿，夺得美网男单冠军。",
)
BAD = WebSearchResult(
    "2026年_百度百科",
    "https://baike.baidu.com/item/2026年",
    "2026年是公历平年，共365天，无闰月，共354天。",
)

GOAL = "联网搜索：2026年美网男单冠军、亚军和决赛大比分。"


class TestPresearchRetry(unittest.TestCase):
    def _run(self, side_effect):
        plan = plan_search("2026年美网男单冠军")
        with mock.patch(
            "perchlm.core.local_team.plan_agent_search",
            return_value=("2026年美网男单冠军", plan),
        ), mock.patch(
            "perchlm.core.local_team.search_web_expanded", side_effect=side_effect
        ) as mocked, mock.patch(
            "perchlm.core.local_team.enrich_search_results", return_value=None
        ), mock.patch(
            "perchlm.core.local_team.time.sleep", return_value=None
        ):
            result = run_agent_presearch(GOAL, AppConfig(search_cache_ttl_minutes=0))
        return result, mocked

    def test_bad_first_result_triggers_retry_and_uses_good_second(self) -> None:
        result, mocked = self._run([[BAD], [GOOD1, GOOD2]])
        self.assertEqual(mocked.call_count, 2)
        self.assertEqual(result.get("attempts"), 2)
        self.assertFalse(result.get("fallback"))
        self.assertGreaterEqual(len(result.get("results") or []), 2)
        ctx = result.get("context") or ""
        self.assertIn("兹维列夫", ctx)
        self.assertNotIn("公历平年", ctx)

    def test_good_first_result_does_not_retry(self) -> None:
        result, mocked = self._run([[GOOD1, GOOD2]])
        self.assertEqual(mocked.call_count, 1)
        self.assertEqual(result.get("attempts"), 1)
        self.assertFalse(result.get("fallback"))
        self.assertIn("兹维列夫", result.get("context") or "")

    def test_all_bad_results_are_flagged_low_relevance_with_warning(self) -> None:
        result, mocked = self._run([[BAD], [BAD]])
        self.assertEqual(mocked.call_count, 2)
        self.assertTrue(result.get("fallback"))
        ctx = result.get("context") or ""
        self.assertIn("未查到", ctx)
        self.assertIn("不要把这些结果当事实", ctx)


if __name__ == "__main__":
    unittest.main()
