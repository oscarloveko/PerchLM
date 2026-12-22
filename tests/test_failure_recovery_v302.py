"""第五轮修复回归：降级直答不再伪装 completed；脚本失败提示先改再跑；搜索去修饰词二次召回。"""

from __future__ import annotations

import tempfile
import unittest
from unittest import mock

from perchlm.core.config import AppConfig
from perchlm.core.local_team import expanded_search_queries, search_web_expanded
from perchlm.core.tool_agent import build_agent_loop
from perchlm.core.websearch import WebSearchResult
from perchlm.core.workspace_tools import build_workspace_tools


class TestFallbackTruthfulness(unittest.TestCase):
    def test_fallback_result_is_marked_fallback(self) -> None:
        from perchlm.ui.pages.extensions_page import _fallback_agent_result

        result = _fallback_agent_result("降级回答正文", [object()])
        self.assertEqual(result.stopped_reason, "fallback")
        self.assertNotEqual(result.stopped_reason, "completed")
        self.assertEqual(result.final_answer, "降级回答正文")
        self.assertEqual(len(result.steps), 1)

    def test_chat_warns_for_fallback(self) -> None:
        from pathlib import Path

        root = Path(__file__).resolve().parents[1]
        text = (root / "perchlm" / "ui" / "pages" / "chat_page.py").read_text(encoding="utf-8")
        self.assertIn('elif reason == "fallback":', text)
        self.assertIn("任务未确认完成", text)


class TestRunPythonFailure(unittest.TestCase):
    def test_nonzero_exit_is_failure_with_fix_hint(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tools = {tool.name: tool for tool in build_workspace_tools(td)}
            bad = "x = 1\nprint(f'第一行\n第二行 {x}')\n"
            tools["write_file"].handler({"path": "bad.py", "content": bad})
            result = tools["run_python_file"].handler({"path": "bad.py"})
            self.assertFalse(result["ok"])
            err = result.get("error", "")
            self.assertIn("exit_code=1", err)
            self.assertIn("SyntaxError", err)
            self.assertIn("先用 write_file 修改脚本", err)
            self.assertIn("不要重复运行同一个未修改的脚本", err)

    def test_success_still_ok(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tools = {tool.name: tool for tool in build_workspace_tools(td)}
            tools["write_file"].handler({"path": "ok.py", "content": "print('fine')\n"})
            result = tools["run_python_file"].handler({"path": "ok.py"})
            self.assertTrue(result["ok"])
            self.assertIn("exit_code=0", result["result"])

    def test_loop_does_not_auto_retry_run_python_file(self) -> None:
        loop, _tools = build_agent_loop(None, "http://127.0.0.1:9/v1", "")
        self.assertIn("run_python_file", loop._no_retry_tools)
        self.assertIn("delegate_task", loop._no_retry_tools)

    def test_project_prompt_mentions_fix_before_rerun(self) -> None:
        from pathlib import Path

        root = Path(__file__).resolve().parents[1]
        text = (root / "perchlm" / "ui" / "pages" / "chat_page.py").read_text(encoding="utf-8")
        self.assertIn("不要原样重复调用同一个失败命令", text)
        self.assertIn("不要用跨行的单引号 f-string", text)


class TestExpandedSearch(unittest.TestCase):
    def test_expanded_queries_remove_season_filler(self) -> None:
        self.assertEqual(
            expanded_search_queries("2026年F1赛季车手总冠军"),
            ["2026年F1赛季车手总冠军", "2026年F1车手总冠军", "F1车手总冠军"],
        )
        self.assertEqual(expanded_search_queries("北京 天气"), ["北京 天气"])
        self.assertEqual(expanded_search_queries(""), [])

    def test_search_web_expanded_merges_and_dedupes(self) -> None:
        a = WebSearchResult("旧结果", "https://example.com/a", "a")
        b = WebSearchResult("冠军加冕", "https://example.com/b", "安东内利加冕")
        calls = []

        def _fake(query, **kwargs):
            calls.append(query)
            if "赛季" in query:
                return [a]
            return [a, b]

        with mock.patch("perchlm.core.local_team.search_web", _fake):
            results = search_web_expanded("2026年F1赛季车手总冠军", AppConfig(), max_results=5)
        self.assertEqual(calls, ["2026年F1赛季车手总冠军", "2026年F1车手总冠军", "F1车手总冠军"])
        urls = [r.url for r in results]
        self.assertIn("https://example.com/b", urls)
        self.assertEqual(len(urls), len(set(urls)))

    def test_search_web_expanded_survives_first_failure(self) -> None:
        b = WebSearchResult("冠军加冕", "https://example.com/b", "安东内利加冕")

        def _fake(query, **kwargs):
            if "赛季" in query:
                raise OSError("旧查询没有结果")
            return [b]

        with mock.patch("perchlm.core.local_team.search_web", _fake):
            results = search_web_expanded("2026年F1赛季车手总冠军", AppConfig(), max_results=5)
        self.assertEqual([r.url for r in results], ["https://example.com/b"])

    def test_search_web_expanded_raises_when_all_fail(self) -> None:
        with mock.patch("perchlm.core.local_team.search_web", side_effect=OSError("全挂了")):
            with self.assertRaises(OSError):
                search_web_expanded("2026年F1赛季车手总冠军", AppConfig(), max_results=5)

    def test_web_search_handler_uses_expanded_search(self) -> None:
        from perchlm.core.local_team import make_web_search_handler

        handler = make_web_search_handler(AppConfig(), max_results=5)
        with mock.patch(
            "perchlm.core.local_team.search_web_expanded",
            return_value=[WebSearchResult("标题", "https://example.com/x", "摘要")],
        ) as mocked, mock.patch("perchlm.core.local_team.enrich_search_results", return_value=None):
            result = handler({"query": "2026年F1赛季车手总冠军"})
        self.assertTrue(result["ok"], result)
        self.assertEqual(mocked.call_args.args[0], "2026年F1赛季车手总冠军")


if __name__ == "__main__":
    unittest.main()
