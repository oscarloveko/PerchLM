"""执行策略/路由/总控回归：自由行为保留，小模型项目任务可真实交付。"""

from __future__ import annotations

import json
import tempfile
import unittest
from unittest import mock
from pathlib import Path
from types import SimpleNamespace

from extensions.agent.loop import AgentRunResult, AgentStepTrace
from perchlm.core.agent_execution import (
    ExecutionCallbacks,
    FreeAgentStrategy,
    GuidedProjectStrategy,
    LongformStrategy,
    ModelProfile,
    PlainAnswerStrategy,
    RunOrchestrator,
    TaskContext,
)
from perchlm.core.model_capabilities import ModelCapabilities
from perchlm.core.tool_agent import execute_agent_tool
from perchlm.core.workspace_acceptance import snapshot_workspace_files
from perchlm.core.workspace_tools import build_workspace_tools
from perchlm.core.subagents import SubagentConfig, SubagentManager


REQUEST = """联网搜索：2026年温网女单冠军是谁、她多大年纪、来自哪个国家。
在工作区写 data.json，记录冠军、年龄、国籍和来源。
写 summarize.py：只用标准库读取 data.json，打印冠军和来源数量，再把同样内容写入 README.md（包含“运行结果”）。
运行 summarize.py，确认成功退出且输出含冠军名字。最终列出文件路径。
"""


def _profile(size: float) -> ModelProfile:
    return ModelProfile(model_name=f"Qwen-{size:g}B", parameter_billions=size)


def _callbacks(
    workspace: str,
    *,
    run_loop=None,
    plain_answer=None,
    delegate=None,
):
    tools = build_workspace_tools(workspace)
    delegations = {"count": 0}

    def _delegate(_role, _task):
        delegations["count"] += 1
        if delegate is not None:
            return delegate(_role, _task)
        return {"ok": True, "result": "复核一致：诺斯科娃，21 岁，捷克。"}

    return ExecutionCallbacks(
        run_loop=run_loop or (lambda _prompt: AgentRunResult(final_answer="自由回答")),
        run_longform=lambda: AgentRunResult(final_answer="长文"),
        plain_answer=plain_answer or (lambda _prompt, _tokens: "正文"),
        execute_tool=lambda name, args: execute_agent_tool(tools, name, args),
        delegate=_delegate,
        delegation_count=lambda: delegations["count"],
    )


class TestModelProfileAndRouting(unittest.TestCase):
    def test_json_generation_uses_raw_model_output_not_prose_extraction(self) -> None:
        root = Path(__file__).resolve().parents[1]
        worker = (root / "perchlm" / "ui" / "pages" / "extensions_page.py").read_text(encoding="utf-8")
        self.assertIn("max_tokens=tokens, extract=False", worker)

    def test_subagent_defaults_fit_small_local_context(self) -> None:
        agent = SubagentConfig.from_dict({"id": "assistant", "name": "通用助手"})
        self.assertEqual(agent.max_prompt_chars, 3200)
        self.assertEqual(agent.max_output_tokens, 512)
        custom = SubagentConfig.from_dict({
            "id": "assistant", "name": "通用助手",
            "max_prompt_chars": 10, "max_output_tokens": 999999,
        })
        self.assertEqual(custom.max_prompt_chars, 1200)
        self.assertEqual(custom.max_output_tokens, 8192)

    def test_programmatic_review_can_disable_subagent_tools(self) -> None:
        agent = SubagentConfig(id="assistant", name="通用助手", enabled=True)
        manager = SubagentManager(None, "http://127.0.0.1:1/v1", "key", [], agents=[agent])
        captured = {}

        def _fake_run(_agent, _task, *, tool_names=None):
            captured["tools"] = tool_names
            return {"ok": True, "result": "复核一致", "error": "", "agent_id": "assistant"}

        manager._run_subagent = _fake_run
        result = manager.delegate({"agent_id": "assistant", "task": "复核", "tool_names": []})
        self.assertTrue(result["ok"])
        self.assertEqual(captured["tools"], [])

    def test_plain_review_uses_plain_chat_without_tool_protocol(self) -> None:
        agent = SubagentConfig(
            id="assistant", name="通用助手", enabled=True,
            endpoint_url="http://127.0.0.1:11436/v1", api_key="key",
        )
        manager = SubagentManager(None, "http://127.0.0.1:11435/v1", "key", [], agents=[agent])
        payload = json.dumps({
            "choices": [{"message": {"content": "结论：诺斯科娃，21 岁，捷克；依据：[1][2]。"}}]
        }, ensure_ascii=False).encode("utf-8")

        class _Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return payload

        with mock.patch("urllib.request.urlopen", return_value=_Response()) as called:
            result = manager.delegate_plain_review("assistant", "请复核")
        self.assertTrue(result["ok"], result)
        request = called.call_args[0][0]
        body = json.loads(request.data.decode("utf-8"))
        self.assertNotIn("tools", body)
        self.assertNotIn("response_format", body)
        self.assertEqual(body["max_tokens"], 384)
        self.assertEqual(body["messages"][1]["content"], "请复核")

    def test_model_size_detection(self) -> None:
        caps = ModelCapabilities(model_name="Qwen2.5-7B-Instruct-Q4_K_M")
        self.assertEqual(ModelProfile.from_capabilities(caps).parameter_billions, 7.0)
        self.assertEqual(ModelProfile.from_capabilities(caps).tier, "small")
        big = ModelCapabilities(model_name="Qwen2.5-32B-Instruct")
        self.assertEqual(ModelProfile.from_capabilities(big).tier, "large")
        unknown = ModelCapabilities(model_name="custom-model")
        self.assertEqual(ModelProfile.from_capabilities(unknown).tier, "unknown")

    def test_auto_routes_small_multifile_project_to_guided(self) -> None:
        task = TaskContext(
            goal=REQUEST,
            goal_for_loop=REQUEST,
            current_request=REQUEST,
            workspace_dir="workspace",
            model_profile=_profile(7),
        )
        strategy, _ = RunOrchestrator(task, _callbacks(".")).choose_strategy()
        self.assertIsInstance(strategy, GuidedProjectStrategy)

    def test_auto_routes_large_model_to_free(self) -> None:
        task = TaskContext(
            goal=REQUEST,
            goal_for_loop=REQUEST,
            current_request=REQUEST,
            workspace_dir="workspace",
            model_profile=_profile(32),
        )
        strategy, _ = RunOrchestrator(task, _callbacks(".")).choose_strategy()
        self.assertIsInstance(strategy, FreeAgentStrategy)

    def test_manual_free_overrides_small_model(self) -> None:
        task = TaskContext(
            goal=REQUEST,
            goal_for_loop=REQUEST,
            current_request=REQUEST,
            workspace_dir="workspace",
            model_profile=_profile(7),
            execution_mode="free",
        )
        strategy, _ = RunOrchestrator(task, _callbacks(".")).choose_strategy()
        self.assertIsInstance(strategy, FreeAgentStrategy)

    def test_longform_has_priority(self) -> None:
        task = TaskContext(
            goal=REQUEST,
            goal_for_loop=REQUEST,
            current_request=REQUEST,
            workspace_dir="workspace",
            model_profile=_profile(7),
            longform=True,
        )
        strategy, _ = RunOrchestrator(task, _callbacks(".")).choose_strategy()
        self.assertIsInstance(strategy, LongformStrategy)

    def test_office_project_does_not_use_text_guided_pipeline(self) -> None:
        request = "在工作区生成 data.json 和 presentation.pptx"
        task = TaskContext(
            goal=request,
            goal_for_loop=request,
            current_request=request,
            workspace_dir="workspace",
            model_profile=_profile(7),
        )
        strategy, _ = RunOrchestrator(task, _callbacks(".")).choose_strategy()
        self.assertIsInstance(strategy, FreeAgentStrategy)


class TestGuidedProjectExecution(unittest.TestCase):
    def test_guided_writes_and_runs_real_files(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "data.json").write_text('{"champion": "旧数据"}', encoding="utf-8")
            (root / "summarize.py").write_text("print('旧脚本')", encoding="utf-8")
            before = snapshot_workspace_files(root)
            code = (
                "import json\n"
                "from pathlib import Path\n"
                "root = Path(__file__).resolve().parent\n"
                "data = json.loads((root / 'data.json').read_text(encoding='utf-8'))\n"
                "print(data['champion'])\n"
                "print('来源数量：1')\n"
            )

            def _plain(prompt, _tokens):
                if "合法 JSON 对象" in prompt:
                    return '{"champion":"诺斯科娃","age":21,"country":"捷克","source":"新华社"}'
                if "Python 脚本" in prompt:
                    return "```python\n" + code + "```"
                return "# 运行结果\n\n冠军：诺斯科娃；年龄：21；国籍：捷克。"

            task = TaskContext(
                goal=REQUEST,
                goal_for_loop=REQUEST,
                current_request=REQUEST,
                workspace_dir=td,
                presearch={"context": "新华社：诺斯科娃，21 岁，捷克。", "results": []},
                workspace_before=before,
                has_simple_agent=True,
                simple_role="assistant",
                model_profile=_profile(7),
            )
            result = RunOrchestrator(task, _callbacks(td, plain_answer=_plain)).run()
            self.assertEqual(result.stopped_reason, "completed", result.final_answer)
            self.assertEqual(result.execution_strategy, "guided")
            self.assertIn("诺斯科娃", (root / "data.json").read_text(encoding="utf-8"))
            self.assertIn("print(data['champion'])", (root / "summarize.py").read_text(encoding="utf-8"))
            self.assertIn("运行结果", (root / "README.md").read_text(encoding="utf-8"))
            self.assertTrue(any(s.tool_name == "run_python_file" and s.ok for s in result.steps))
            self.assertTrue((root / ".perchlm_backups").is_dir())

    def test_guided_repairs_python_then_uses_real_run(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            before = snapshot_workspace_files(td)
            code_calls = {"n": 0}

            def _plain(prompt, _tokens):
                if "合法 JSON 对象" in prompt:
                    return '{"champion":"诺斯科娃","age":21,"country":"捷克","source":"新华社"}'
                if "Python 脚本" in prompt:
                    code_calls["n"] += 1
                    if code_calls["n"] == 1:
                        return "def broken(:\n    pass"
                    return "import json\nfrom pathlib import Path\ndata=json.loads((Path(__file__).parent/'data.json').read_text(encoding='utf-8'))\nprint(data['champion'])\nprint('来源数量：1')"
                return "# 运行结果\n\n诺斯科娃"

            task = TaskContext(
                goal=REQUEST,
                goal_for_loop=REQUEST,
                current_request=REQUEST,
                workspace_dir=td,
                workspace_before=before,
                model_profile=_profile(7),
                execution_mode="guided",
            )
            result = RunOrchestrator(task, _callbacks(td, plain_answer=_plain)).run()
            self.assertEqual(result.stopped_reason, "completed", result.final_answer)
            self.assertEqual(code_calls["n"], 2)
            run_steps = [s for s in result.steps if s.tool_name == "run_python_file" and s.ok]
            self.assertTrue(run_steps)
            self.assertIn("exit_code=0", run_steps[-1].observation)

    def test_guided_scaffold_is_last_resort_and_runs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            calls = {"code": 0}

            def _plain(prompt, _tokens):
                if "合法 JSON 对象" in prompt:
                    return '{"champion":"诺斯科娃","age":21,"country":"捷克","source":["新华社","澎湃"]}'
                if "Python 脚本" in prompt:
                    calls["code"] += 1
                    return "raise RuntimeError('模型脚本仍然失败')"
                return ""

            task = TaskContext(
                goal=REQUEST,
                goal_for_loop=REQUEST,
                current_request=REQUEST,
                workspace_dir=td,
                workspace_before=snapshot_workspace_files(td),
                model_profile=_profile(7),
                execution_mode="guided",
            )
            result = RunOrchestrator(task, _callbacks(td, plain_answer=_plain)).run()
            self.assertEqual(result.stopped_reason, "completed", result.final_answer)
            self.assertEqual(calls["code"], 2)
            self.assertIn("source数量：2", (Path(td) / "README.md").read_text(encoding="utf-8"))
            self.assertTrue(any(s.tool_name == "run_python_file" and s.ok for s in result.steps))

    def test_guided_invalid_json_never_claims_completed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            task = TaskContext(
                goal=REQUEST,
                goal_for_loop=REQUEST,
                current_request=REQUEST,
                workspace_dir=td,
                workspace_before=snapshot_workspace_files(td),
                model_profile=_profile(7),
                execution_mode="guided",
            )
            result = RunOrchestrator(
                task, _callbacks(td, plain_answer=lambda _p, _t: "不是 JSON")
            ).run()
            self.assertEqual(result.stopped_reason, "incomplete")
            self.assertIn("未生成合法 JSON", result.deliverable_detail)
            self.assertFalse((Path(td) / "summarize.py").exists())

    def test_required_subagent_failure_is_incomplete_not_file_success(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            task = TaskContext(
                goal=REQUEST,
                goal_for_loop=REQUEST,
                current_request="必须先委派子模型复核并写出依据。\n" + REQUEST,
                workspace_dir=td,
                workspace_before=snapshot_workspace_files(td),
                has_simple_agent=True,
                simple_role="assistant",
                model_profile=_profile(7),
                execution_mode="guided",
            )
            callbacks = _callbacks(
                td,
                delegate=lambda _r, _t: {"ok": False, "error": "HTTP 400"},
            )
            result = RunOrchestrator(task, callbacks).run()
            self.assertEqual(result.stopped_reason, "incomplete")
            self.assertIn("HTTP 400", result.deliverable_detail)
            self.assertFalse((Path(td) / "data.json").exists())

    def test_placeholder_review_is_retried_with_specific_prompt(self) -> None:
        calls = {"n": 0}

        def _delegate(_role, _task):
            calls["n"] += 1
            if calls["n"] == 1:
                return {"ok": True, "result": "最终正文"}
            return {"ok": True, "result": "结论：诺斯科娃，21 岁，捷克；依据：[1][2]。"}

        task = TaskContext(
            goal=REQUEST,
            goal_for_loop=REQUEST,
            current_request=REQUEST,
            has_simple_agent=True,
            simple_role="assistant",
            presearch={"context": "资料"},
        )
        strategy = GuidedProjectStrategy()
        review = strategy._review_facts(task, _callbacks(".", delegate=_delegate))
        self.assertTrue(strategy.review_ok)
        self.assertEqual(calls["n"], 2)
        self.assertIn("诺斯科娃", review)

    def test_missing_source_count_is_repaired_not_accepted(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            calls = {"code": 0}

            def _plain(prompt, _tokens):
                if "合法 JSON 对象" in prompt:
                    return '{"champion":"诺斯科娃","age":21,"country":"捷克","source":"新华社"}'
                if "Python 脚本" in prompt:
                    calls["code"] += 1
                    suffix = "" if calls["code"] == 1 else "\nprint('来源数量：1')"
                    return "import json\nfrom pathlib import Path\ndata=json.loads((Path(__file__).parent/'data.json').read_text(encoding='utf-8'))\nprint(data['champion'])" + suffix
                return "# 运行结果\n诺斯科娃"

            task = TaskContext(
                goal=REQUEST,
                goal_for_loop=REQUEST,
                current_request=REQUEST,
                workspace_dir=td,
                workspace_before=snapshot_workspace_files(td),
                model_profile=_profile(7),
                execution_mode="guided",
            )
            result = RunOrchestrator(task, _callbacks(td, plain_answer=_plain)).run()
            self.assertEqual(result.stopped_reason, "completed", result.final_answer)
            self.assertEqual(calls["code"], 2)
            self.assertIn("来源数量：1", (Path(td) / "summarize.py").read_text(encoding="utf-8"))


class TestFreeFallbackAndRepair(unittest.TestCase):
    def test_plain_fallback_is_not_completed(self) -> None:
        previous = AgentRunResult(final_answer="模型失败", stopped_reason="error")
        task = TaskContext(
            goal="搜索冠军",
            goal_for_loop="搜索冠军",
            current_request="搜索冠军",
            presearch={"results": [SimpleNamespace(title="t", snippet="s")], "context": "资料"},
        )
        result = PlainAnswerStrategy(previous).run(
            task, _callbacks(".", plain_answer=lambda _p, _t: "# 答案\n有依据的内容")
        )
        self.assertEqual(result.stopped_reason, "fallback")
        self.assertIn("有依据", result.final_answer)

    def test_free_auto_delegates_and_synthesizes(self) -> None:
        calls = {"run": 0}

        def _run_loop(_prompt):
            calls["run"] += 1
            return AgentRunResult(final_answer="整合后的回答" if calls["run"] > 1 else "主模型初稿")

        task = TaskContext(
            goal=REQUEST,
            goal_for_loop=REQUEST,
            current_request=REQUEST,
            has_simple_agent=True,
            simple_role="reviewer",
        )
        result = FreeAgentStrategy().run(task, _callbacks(".", run_loop=_run_loop))
        self.assertEqual(calls["run"], 2)
        self.assertEqual(result.final_answer, "整合后的回答")

    def test_orchestrator_repairs_missing_files_before_completed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            request = "在工作区写 data.json 和 README.md，记录冠军。"
            calls = {"n": 0}
            orch = None

            def _run_loop(prompt):
                calls["n"] += 1
                if "工作区交付检查" not in prompt:
                    return AgentRunResult(final_answer="只回答，没写文件")
                # v4.0.0：通过暂存区工具写入，正式工作区只在验收通过后提交
                orch.active_callbacks.execute_tool("write_file", {"path": "data.json", "content": '{"champion":"诺斯科娃"}'})
                orch.active_callbacks.execute_tool("write_file", {"path": "README.md", "content": "# 运行结果\n诺斯科娃"})
                return AgentRunResult(final_answer="已补齐文件")

            task = TaskContext(
                goal=request,
                goal_for_loop=request,
                current_request=request,
                workspace_dir=td,
                workspace_before=snapshot_workspace_files(td),
                model_profile=_profile(32),
            )
            orch = RunOrchestrator(task, _callbacks(td, run_loop=_run_loop))
            result = orch.run()
            self.assertEqual(result.stopped_reason, "completed")
            self.assertEqual(calls["n"], 2)
            self.assertTrue((Path(td) / "README.md").is_file())


if __name__ == "__main__":
    unittest.main()
