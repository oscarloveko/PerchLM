"""主智能体 / 子智能体委派测试（无网络、无真实模型）。"""

from __future__ import annotations

import http.server
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from perchlm.core.config import AppConfig
from perchlm.core.local_team import (
    LocalSubagentServer,
    clean_agent_search_query,
    make_simple_subagent,
    plan_agent_search,
)
from perchlm.core.subagents import (
    MAX_DELEGATIONS_PER_RUN,
    SubagentConfig,
    SubagentManager,
    SubagentStore,
)
from perchlm.core.tool_agent import AgentTool, build_agent_loop
from perchlm.core.websearch import (
    WebSearchResult,
    enrich_search_results,
    parse_toutiao_html,
    search_relevance_score,
)


def _agent(**overrides):
    data = {
        "id": "worker",
        "name": "测试子智能体",
        "enabled": True,
        "system_prompt": "你是测试员，直接给出简短答案。",
        "max_steps": 2,
        "timeout_seconds": 10,
        "tools": [],
    }
    data.update(overrides)
    return SubagentConfig.from_dict(data)


class _JsonEndpoint(http.server.BaseHTTPRequestHandler):
    response_content = "子智能体通过真实 HTTP 接口返回答案"

    def log_message(self, format, *args):  # noqa: A002
        return

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        content = json.dumps(
            {"thought": "直接回答", "content": self.response_content},
            ensure_ascii=False,
        )
        payload = json.dumps(
            {"choices": [{"message": {"content": content}}]}, ensure_ascii=False
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


class TestSubagentConfigAndStore(unittest.TestCase):
    def test_defaults_save_load_and_repair(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "agents.json"
            store = SubagentStore(path)
            defaults = store.load()
            self.assertEqual({agent.id for agent in defaults}, {"researcher", "reviewer"})
            self.assertTrue(all(not agent.enabled for agent in defaults))
            self.assertFalse(path.exists())

            store.save([_agent(), _agent(id="reviewer", enabled=False)])
            loaded = SubagentStore(path).load()
            self.assertEqual({agent.id for agent in loaded}, {"worker", "reviewer"})

            path.write_text("{broken", encoding="utf-8")
            broken = SubagentStore(path)
            self.assertEqual(broken.load(), [])
            self.assertTrue(broken.last_errors)

            with self.assertRaises(ValueError):
                SubagentConfig.from_dict({"id": "Bad ID", "name": "x"})
            with self.assertRaises(ValueError):
                SubagentConfig.from_dict(
                    {"id": "worker", "name": "x", "endpoint_url": "ftp://example.com"}
                )
            cfg = SubagentConfig.from_dict(
                {
                    "id": "worker",
                    "name": "x",
                    "tools": ["delegate_task", "kb_search", "kb_search"],
                }
            )
            self.assertEqual(cfg.tools, ["kb_search"])


class TestLocalTwoModelMode(unittest.TestCase):
    def test_simple_role_presets_and_override(self) -> None:
        agent = make_simple_subagent("researcher", "http://127.0.0.1:11436/v1", "key")
        self.assertTrue(agent.enabled)
        self.assertEqual(agent.id, "researcher")
        self.assertEqual(agent.tools, ["kb_search"])
        self.assertEqual(agent.endpoint_url, "http://127.0.0.1:11436/v1")
        self.assertEqual(agent.api_key, "key")
        manager = SubagentManager(
            None,
            "http://127.0.0.1:11435/v1",
            "main-key",
            [],
            agents=[agent],
        )
        self.assertEqual([a.id for a in manager.agents], ["researcher"])
        self.assertTrue(manager.has_enabled_agents)
        self.assertEqual(manager.build_delegate_tool().name, "delegate_task")

    def test_local_subagent_server_uses_free_port_cpu_and_stops(self) -> None:
        captured: list[AppConfig] = []

        class FakeScheduler:
            started_config = None

            @classmethod
            def find_available_port(cls, host, start_port):
                return 11888

            def __init__(self):
                self.running = False
                self.stopped = False

            def start(self, cfg):
                self.active_config = cfg
                self.running = True
                FakeScheduler.started_config = cfg
                captured.append(cfg)
                return []

            def is_running(self):
                return self.running

            def stop(self):
                self.running = False
                self.stopped = True
                self.active_config = None

        class FakeResponse:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        with tempfile.TemporaryDirectory() as td:
            model_path = Path(td) / "sub.gguf"
            model_path.write_bytes(b"GGUF")
            with mock.patch(
                "perchlm.core.local_team.InferenceScheduler", FakeScheduler
            ), mock.patch(
                "perchlm.core.local_team.urllib.request.urlopen",
                return_value=FakeResponse(),
            ):
                server = LocalSubagentServer(AppConfig(api_key="test-key"), str(model_path))
                ok, error = server.start(timeout=5)
            self.assertTrue(ok, error)
            self.assertEqual(server.endpoint_url, "http://127.0.0.1:11888/v1")
            cfg = FakeScheduler.started_config
            self.assertIsNotNone(cfg)
            self.assertEqual(cfg.port, 11888)
            self.assertEqual(cfg.gpu_layers, 0)
            self.assertEqual(cfg.context_size, 2048)
            self.assertEqual(cfg.api_key, "test-key")
            server.stop()
            self.assertFalse(server.is_running)


class TestAgentWebSearch(unittest.TestCase):
    def test_agent_search_decision_and_web_tool(self) -> None:
        query, plan = plan_agent_search("子模型查中国各地天气，主模型总结成报告")
        self.assertEqual(query, "中国各地 天气")
        self.assertEqual(plan.intent, "weather")
        self.assertEqual(plan_agent_search("潞河中学校长是谁")[0], "潞河中学 校长")
        self.assertEqual(clean_agent_search_query("收集北京演唱会信息 做一个报表"), "北京演唱会")
        self.assertEqual(plan_agent_search("收集北京演唱会信息 做一个报表")[0], "北京演唱会")
        screenshot_goal = "调研一下全国的演唱会情况 给我做一个word版总结 你们自己分工"
        self.assertEqual(clean_agent_search_query(screenshot_goal), "全国 演唱会")
        self.assertEqual(plan_agent_search(screenshot_goal)[0], "全国 演唱会")
        writing_hint = (
            "人类是否应该回应外星信号\n"
            "我要的写一篇文章 不是这种 写文章 必须支持一个观点 一定要不少于2000字 "
            "检查以后给我 你们两个自由分工 写上面我给出的那个议题"
        )
        self.assertEqual(clean_agent_search_query(writing_hint), "人类是否应该回应外星信号")
        self.assertEqual(plan_agent_search(writing_hint)[0], "人类是否应该回应外星信号")
        delivery_goal = (
            "给我写一篇关于人类是否应该回应外星信号 一个查资料 一个写文章 要2000字 "
            "word版 检查2000字足够了再交付给我"
        )
        self.assertEqual(clean_agent_search_query(delivery_goal), "人类是否应该回应外星信号")
        self.assertEqual(plan_agent_search(delivery_goal)[0], "人类是否应该回应外星信号")
        self.assertEqual(plan_agent_search("做一个关于北京演唱会的PPT")[0], "北京演唱会")
        self.assertEqual(plan_agent_search("你好")[0], "")
        self.assertEqual(plan_agent_search("帮我写一段 Python 排序")[0], "")

        agent = make_simple_subagent(
            "researcher", "http://127.0.0.1:11436/v1", "key", include_web_search=True
        )
        self.assertIn("web_search", agent.tools)
        with tempfile.TemporaryDirectory() as td:
            loop, tools = build_agent_loop(
                None,
                "http://127.0.0.1:9/v1",
                "",
                max_steps=2,
                subagent_config_path=Path(td) / "missing-agents.json",
                web_search_handler=lambda args: {"ok": True, "result": "搜索结果"},
            )
        self.assertIn("web_search", [tool.name for tool in tools])
        self.assertIn("web_search", [tool.name for tool in loop.subagent_manager.parent_tools])

    def test_toutiao_parser_unwraps_real_url_and_scores_relevance(self) -> None:
        import urllib.parse

        target = "https://m.bendibao.com/show924560.html"
        href = "/search/jump?aid=1455&jtoken=test&url=" + urllib.parse.quote(target, safe="")
        markup = (
            "<html><body><div class='result-content'>"
            f"<a class='l-card-title' href='{href}'>2026全国演唱会时间表</a>"
            "<div class='l-natural_summary'>全国演唱会 2026 时间表与排期，持续更新</div>"
            "</div></body></html>"
        )
        results = parse_toutiao_html(markup, max_results=5)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].url, target)
        self.assertIn("演唱会", results[0].title)
        self.assertGreaterEqual(
            search_relevance_score("全国 演唱会 2026 时间表", results), 0.5
        )

    def test_agent_prompt_is_trimmed_to_context_budget(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            loop, _tools = build_agent_loop(
                None,
                "http://127.0.0.1:9/v1",
                "",
                max_steps=2,
                subagent_config_path=Path(td) / "missing-agents.json",
                web_search_handler=lambda args: {"ok": True, "result": "搜索"},
            )
        model = loop.model_step_fn
        messages = [
            {"role": "user", "content": "调研全国演唱会情况 " + "请详细分析 " * 80},
            {"role": "assistant", "content": "{\"tool_call\":{\"name\":\"web_search\"}}"},
            {"role": "tool", "content": "很长的搜索结果 " * 1000},
        ]
        system = model._build_model_messages(messages)[0]["content"]
        self.assertLessEqual(len(system), model.max_prompt_chars)
        self.assertIn("调研全国演唱会情况", system)

    def test_search_result_page_enrichment_extracts_real_forecast(self) -> None:
        page = (
            "<html><head><title>北京天气</title></head><body>"
            "<nav>导航 热门城市</nav><main><h1>北京天气预报</h1>"
            "<p>21日（今天） 晴 -7℃</p><p>22日（明天） 晴转多云 3℃ / -7℃</p>"
            "</main></body></html>"
        ).encode("utf-8")

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(page)))
                self.end_headers()
                self.wfile.write(page)

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_address[1]}/weather"
            results = [WebSearchResult(title="北京天气预报", url=url, snippet="")]
            enrich_search_results(results, max_pages=1, timeout=3, max_chars=900)
            self.assertIn("页面摘录", results[0].snippet)
            self.assertIn("21日（今天） 晴 -7℃", results[0].snippet)
            self.assertIn("22日（明天）", results[0].snippet)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)


class TestSubagentDelegation(unittest.TestCase):
    def test_validation_limits_and_abort(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "agents.json"
            SubagentStore(path).save(
                [_agent(), _agent(id="off", enabled=False), _agent(id="other")]
            )
            manager = SubagentManager(None, "http://127.0.0.1:9/v1", "", [], config_path=path)
            with mock.patch.object(
                manager,
                "_run_subagent",
                return_value={"ok": True, "result": "ok", "error": "", "agent_id": "worker"},
            ) as run:
                self.assertFalse(manager.delegate({"agent_id": "missing", "task": "x"})["ok"])
                self.assertFalse(manager.delegate({"agent_id": "off", "task": "x"})["ok"])
                self.assertFalse(manager.delegate({"agent_id": "worker", "task": ""})["ok"])
                for _ in range(MAX_DELEGATIONS_PER_RUN):
                    self.assertTrue(manager.delegate({"agent_id": "worker", "task": "x"})["ok"])
                self.assertFalse(manager.delegate({"agent_id": "worker", "task": "x"})["ok"])
                self.assertEqual(run.call_count, MAX_DELEGATIONS_PER_RUN)
                self.assertEqual(manager.delegation_count, MAX_DELEGATIONS_PER_RUN)

            stopped = SubagentManager(None, "http://127.0.0.1:9/v1", "", [], config_path=path)
            stopped.abort()
            result = stopped.delegate({"agent_id": "worker", "task": "x"})
            self.assertFalse(result["ok"])
            self.assertEqual(stopped.delegation_count, 0)

    def test_real_http_subagent_flow(self) -> None:
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _JsonEndpoint)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as td:
                path = Path(td) / "agents.json"
                SubagentStore(path).save([_agent()])
                manager = SubagentManager(
                    None,
                    f"http://127.0.0.1:{server.server_address[1]}/v1",
                    "test-key",
                    [],
                    config_path=path,
                )
                result = manager.delegate({"agent_id": "worker", "task": "直接回答"})
                self.assertTrue(result["ok"], result)
                self.assertEqual(result["result"], _JsonEndpoint.response_content)
                self.assertEqual(manager.delegation_count, 1)
        finally:
            server.shutdown()
            server.server_close()

    def test_child_tools_exclude_delegate_and_disabled_means_no_tool(self) -> None:
        kb_tool = AgentTool(
            name="kb_search",
            description="本地检索",
            parameters={"type": "object", "properties": {}},
            handler=lambda args: {"ok": True, "result": "kb"},
        )
        delegate_tool = AgentTool(
            name="delegate_task",
            description="不应传给子智能体",
            parameters={"type": "object", "properties": {}},
            handler=lambda args: {"ok": False, "error": "no"},
        )
        captured_tool_lists: list[list[str]] = []

        class FakeModel:
            def __init__(self, endpoint_url, api_key, tools, **kwargs):
                captured_tool_lists.append([tool.name for tool in tools])

            def __call__(self, messages):
                return {"thought": "完成", "content": "子答案"}

        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "agents.json"
            SubagentStore(path).save([_agent()])
            with mock.patch(
                "perchlm.core.tool_agent.build_agent_tools",
                return_value=[kb_tool, delegate_tool],
            ):
                manager = SubagentManager(
                    object(),
                    "http://127.0.0.1:9/v1",
                    "",
                    [kb_tool, delegate_tool],
                    config_path=path,
                )
                self.assertEqual([t.name for t in manager.parent_tools], ["kb_search"])
                with mock.patch("perchlm.core.tool_agent.LocalAgentModel", FakeModel):
                    result = manager._run_subagent(manager.agents[0], "请直接回答")
                self.assertTrue(result["ok"], result)
                self.assertEqual(captured_tool_lists[-1], ["kb_search"])

            with mock.patch(
                "perchlm.core.tool_agent.build_agent_tools",
                return_value=[kb_tool],
            ):
                _, tools = build_agent_loop(
                    object(),
                    "http://127.0.0.1:9/v1",
                    "",
                    subagent_config_path=path,
                )
            names = [tool.name for tool in tools]
            self.assertEqual(names.count("delegate_task"), 1)

            disabled_path = Path(td) / "disabled.json"
            SubagentStore(disabled_path).save([_agent(enabled=False)])
            with mock.patch(
                "perchlm.core.tool_agent.build_agent_tools",
                return_value=[kb_tool],
            ):
                _, disabled_tools = build_agent_loop(
                    object(),
                    "http://127.0.0.1:9/v1",
                    "",
                    subagent_config_path=disabled_path,
                )
            self.assertNotIn("delegate_task", [t.name for t in disabled_tools])

    def test_abort_propagates_to_running_subagent(self) -> None:
        started = threading.Event()
        gate = threading.Event()

        class BlockingModel:
            def __init__(self, endpoint_url, api_key, tools, **kwargs):
                pass

            def __call__(self, messages):
                started.set()
                gate.wait(timeout=2)
                return {"thought": "完成", "content": "不应该继续"}

        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "agents.json"
            SubagentStore(path).save([_agent()])
            manager = SubagentManager(None, "http://127.0.0.1:9/v1", "", [], config_path=path)
            results: list[dict] = []
            with mock.patch("perchlm.core.tool_agent.LocalAgentModel", BlockingModel):
                worker = threading.Thread(
                    target=lambda: results.append(
                        manager.delegate({"agent_id": "worker", "task": "长时间任务"})
                    )
                )
                worker.start()
                self.assertTrue(started.wait(timeout=2))
                manager.abort()
                gate.set()
                worker.join(timeout=3)
            self.assertFalse(worker.is_alive())
            self.assertFalse(results[0]["ok"])
            self.assertIn("停止", results[0]["error"])

    def test_subagent_can_recover_after_a_failed_tool_step(self) -> None:
        calls: list[int] = []

        class FakeSequenceModel:
            def __init__(self, endpoint_url, api_key, tools, **kwargs):
                self.tools = tools

            def __call__(self, messages):
                calls.append(1)
                if len(calls) == 1:
                    return {
                        "thought": "先尝试检索",
                        "tool_call": {"name": "kb_search", "arguments": {"query": "x"}},
                    }
                return {"thought": "工具失败后已换策略", "content": "最终仍然完成"}

        failing_tool = AgentTool(
            name="kb_search",
            description="临时失败的检索",
            parameters={"type": "object", "properties": {}},
            handler=lambda args: {"ok": False, "error": "临时网络错误"},
        )
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "agents.json"
            SubagentStore(path).save([_agent()])
            manager = SubagentManager(None, "http://127.0.0.1:9/v1", "", [], config_path=path)
            manager.parent_tools = [failing_tool]
            with mock.patch("perchlm.core.tool_agent.LocalAgentModel", FakeSequenceModel):
                result = manager.delegate({"agent_id": "worker", "task": "尝试后换策略"})
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["result"], "最终仍然完成")
            self.assertGreaterEqual(len(calls), 2)


if __name__ == "__main__":
    unittest.main()
