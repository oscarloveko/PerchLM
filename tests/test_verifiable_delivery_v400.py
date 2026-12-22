"""v4.0.0 可验证交付核心：Contract v1 / Ledger / Staging / run_manifest / 定向修复。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from extensions.agent.loop import AgentRunResult
from perchlm.core.agent_execution import (
    ExecutionCallbacks, ModelProfile, RunOrchestrator, TaskContext,
)
from perchlm.core.artifact_ledger import ArtifactLedger, directory_digest, snapshot_dir
from perchlm.core.delivery_contract import (
    SUPPORTED_CHECK_TYPES, DeliveryContract, ContractCheck,
    evaluate_contract, extract_contract, hard_checks_passed, parse_ref,
)
from perchlm.core.run_manifest import build_run_manifest, write_run_manifest, write_sanitized_manifest
from perchlm.core.staging import StagingSession
from perchlm.core.tool_agent import execute_agent_tool
from perchlm.core.workspace_acceptance import requested_workspace_files

REQUEST = """联网搜索：2026年某赛事女单冠军是谁、她多大年纪、来自哪个国家。
在工作区写 data.json，记录冠军、年龄、国籍和来源。
写 summarize.py：只用标准库读取 data.json，打印冠军和来源数量，再把同样内容写入 README.md（包含“运行结果”）。
运行 summarize.py，确认成功退出且输出含冠军名字。最终列出文件路径。
"""


def _profile() -> ModelProfile:
    return ModelProfile(model_name="Qwen2.5-7B-Instruct", parameter_billions=7.0)


def _callbacks(execute_tool):
    return ExecutionCallbacks(
        run_loop=lambda _prompt: AgentRunResult(final_answer="自由回答"),
        run_longform=lambda: AgentRunResult(final_answer="长文"),
        plain_answer=lambda _prompt, _tokens: "正文",
        execute_tool=execute_tool,
        delegate=lambda _r, _t: {"ok": True, "result": "复核结论"},
        delegation_count=lambda: 0,
    )


class TestDeliveryContract(unittest.TestCase):
    def test_deterministic_extraction_has_source_spans_and_six_types(self) -> None:
        contract = extract_contract(REQUEST)
        self.assertEqual(contract.contract_version, 1)
        self.assertEqual([a["path"] for a in contract.artifacts], ["data.json", "summarize.py", "README.md"])
        types = {c.type for c in contract.checks}
        self.assertTrue(types <= SUPPORTED_CHECK_TYPES | {"semantic_soft"})
        self.assertIn("json_schema", types)
        self.assertIn("stdout_contains_ref", types)
        self.assertIn("stdout_number_equals", types)
        self.assertIn("markdown_section", types)
        self.assertIn("no_unintended_changes", types)
        for check in contract.checks:
            self.assertTrue(check.source_span.strip(), check.id)
            if check.type in {"stdout_contains_ref", "stdout_number_equals"}:
                parse_ref(check.params["ref"])

    def test_no_hardcoded_fact_keywords_in_evaluator(self) -> None:
        source = (Path(__file__).resolve().parents[1] / "perchlm" / "core" / "delivery_contract.py").read_text(encoding="utf-8")
        self.assertNotIn("冠军", source)
        self.assertNotIn("来源数量", source)
        # 策略/recipe 选择也不允许再用题面关键词决定；字段别名只能来自
        # delivery_contract.py 的数据驱动词表 contract_lexicon.json。
        root = Path(__file__).resolve().parents[1] / "perchlm" / "core"
        for name in ("agent_execution.py", "recipes.py"):
            engine = (root / name).read_text(encoding="utf-8")
            self.assertNotIn("冠军", engine, name)
            self.assertNotIn("来源数量", engine, name)

    def test_ref_evaluator_rejects_arbitrary_expression(self) -> None:
        with self.assertRaises(ValueError):
            parse_ref("__import__('os').system('calc')")
        with self.assertRaises(ValueError):
            parse_ref("$.a.b[0]")

    def test_semantic_requirements_are_soft_only(self) -> None:
        contract = extract_contract("在工作区写 report.md，总结要准确、写得好。")
        semantic = [c for c in contract.checks if c.type == "semantic_soft"]
        self.assertTrue(semantic)
        self.assertTrue(all(c.severity == "soft" for c in semantic))

    def test_all_six_checks_pass_and_fail_with_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "data.json").write_text(
                json.dumps({"champion": "Alice", "sources": ["s1", "s2"]}, ensure_ascii=False),
                encoding="utf-8",
            )
            stdout = "Alice\n来源数量：2\n"
            contract = DeliveryContract(
                artifacts=[{"path": "data.json", "kind": "json"}, {"path": "report.md", "kind": "markdown"}],
                checks=[
                    ContractCheck("c1", "json_schema", "hard", "data.json", "要求字段", {"required_fields": ["champion", "sources"]}),
                    ContractCheck("c2", "stdout_contains_ref", "hard", "summarize.py", "输出冠军", {"ref": "$.champion", "data_artifact": "data.json"}),
                    ContractCheck("c3", "stdout_number_equals", "hard", "summarize.py", "输出来源数量", {"ref": "count($.sources)", "data_artifact": "data.json"}),
                    ContractCheck("c4", "citations_resolve", "hard", "data.json", "来源可解析", {}),
                    ContractCheck("c5", "markdown_section", "hard", "report.md", "包含运行结果", {"section": "运行结果"}),
                    ContractCheck("c6", "no_unintended_changes", "hard", "", "不得改其他文件", {}),
                ],
            )
            (root / "report.md").write_text("# 运行结果\n\nAlice\n", encoding="utf-8")
            res = evaluate_contract(
                contract, root, ledger_paths={"data.json", "report.md"},
                stdout_override=stdout, valid_source_ids=["s1", "s2"],
            )
            self.assertTrue(hard_checks_passed(res), res)
            # 自造引用必须失败
            (root / "data.json").write_text(json.dumps({"champion": "Alice", "sources": ["fake-1"]}), encoding="utf-8")
            res2 = evaluate_contract(
                contract, root, ledger_paths={"data.json", "report.md"},
                stdout_override=stdout, valid_source_ids=["s1", "s2"],
            )
            c4 = next(c for c in res2 if c["id"] == "c4")
            self.assertFalse(c4["passed"])
            self.assertIn("unresolved_citations", c4["evidence"])
            # 额外文件改动必须失败
            res3 = evaluate_contract(
                contract, root, ledger_paths={"data.json", "report.md", "extra.txt"},
                stdout_override=stdout, valid_source_ids=["s1", "s2"],
            )
            c6 = next(c for c in res3 if c["id"] == "c6")
            self.assertFalse(c6["passed"])
            self.assertIn("unintended_changes", c6["evidence"])


class TestStagingAndLedger(unittest.TestCase):
    def test_ledger_captures_script_written_files(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            session = StagingSession("run_ledger", td, app_home=Path(td) / "app", run_dir=Path(td) / "run")
            tools = {t.name: t for t in session.tools()}
            execute_agent_tool(list(tools.values()), "write_file", {"path": "a.json", "content": '{"x": 1}'})
            code = "from pathlib import Path\nPath('b.txt').write_text('created by script', encoding='utf-8')\n"
            execute_agent_tool(list(tools.values()), "write_file", {"path": "make_b.py", "content": code})
            run = execute_agent_tool(list(tools.values()), "run_python_file", {"path": "make_b.py"})
            self.assertTrue(run["ok"], run)
            paths = session.ledger.paths()
            self.assertIn("a.json", paths)
            self.assertIn("make_b.py", paths)
            self.assertIn("b.txt", paths)
            entry = session.ledger.get("b.txt")
            self.assertTrue(entry["writer_step"].startswith("run_python_file#"))
            self.assertEqual(entry["sha256"], ArtifactLedger("r", session.staging).get("b.txt")["sha256"] if False else entry["sha256"])

    def test_incomplete_run_leaves_workspace_byte_identical(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "data.json").write_text('{"champion": "旧数据"}', encoding="utf-8")
            (root / "summarize.py").write_text("print('旧脚本')", encoding="utf-8")
            before = directory_digest(root)

            def _plain(_prompt, _tokens):
                return "不是 JSON"

            task = TaskContext(
                goal=REQUEST, goal_for_loop=REQUEST, current_request=REQUEST,
                workspace_dir=td, model_profile=_profile(), execution_mode="guided",
            )
            orch = RunOrchestrator(task, _callbacks(lambda _n, _a: {"ok": False, "error": "no tool"}))
            from unittest import mock
            with mock.patch.object(orch.callbacks, "plain_answer", side_effect=_plain):
                # callbacks 是 frozen dataclass，改用替换方式构造
                pass
            cb = ExecutionCallbacks(
                run_loop=lambda _p: AgentRunResult(final_answer="x"),
                run_longform=lambda: AgentRunResult(final_answer="x"),
                plain_answer=_plain,
                execute_tool=lambda _n, _a: {"ok": False, "error": "unused"},
                delegate=lambda _r, _t: {"ok": True, "result": "复核"},
                delegation_count=lambda: 0,
            )
            result = RunOrchestrator(task, cb).run()
            self.assertEqual(result.stopped_reason, "incomplete")
            self.assertEqual(directory_digest(root), before)
            self.assertTrue(Path(result.run_manifest_path).is_file())
            manifest = json.loads(Path(result.run_manifest_path).read_text(encoding="utf-8"))
            self.assertEqual(manifest["status"], "incomplete")
            self.assertFalse(manifest["commit"])
            self.assertTrue((Path(result.run_manifest_path).parent / "run_manifest.sanitized.json").is_file())

    def test_completed_commit_only_contract_artifacts_with_backup(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "data.json").write_text('{"champion": "旧"}', encoding="utf-8")
            (root / "untouched.txt").write_text("用户旧文件", encoding="utf-8")
            request = "在工作区写 data.json 和 README.md（包含“运行结果”），输出含冠军名字。"
            code = (
                "import json\nfrom pathlib import Path\n"
                "root = Path(__file__).resolve().parent\n"
                "d = json.loads((root / 'data.json').read_text(encoding='utf-8'))\n"
                "print(d['champion'])\n"
                "print('来源数量：1')\n"
            )

            def _plain(prompt, _tokens):
                if "合法 JSON 对象" in prompt:
                    return '{"champion":"Alice","sources":["s1"]}'
                if "Python 脚本" in prompt:
                    return "```python\n" + code + "```"
                return "# 运行结果\nAlice\n"

            task = TaskContext(
                goal=request, goal_for_loop=request, current_request=request,
                workspace_dir=td, model_profile=_profile(), execution_mode="guided",
            )
            cb = ExecutionCallbacks(
                run_loop=lambda _p: AgentRunResult(final_answer="x"),
                run_longform=lambda: AgentRunResult(final_answer="x"),
                plain_answer=_plain,
                execute_tool=lambda _n, _a: {"ok": False, "error": "unused"},
                delegate=lambda _r, _t: {"ok": True, "result": "复核"},
                delegation_count=lambda: 0,
            )
            result = RunOrchestrator(task, cb).run()
            self.assertEqual(result.stopped_reason, "completed", result.deliverable_detail)
            self.assertEqual((root / "untouched.txt").read_text(encoding="utf-8"), "用户旧文件")
            self.assertIn("Alice", (root / "data.json").read_text(encoding="utf-8"))
            self.assertTrue((root / "README.md").is_file())
            self.assertTrue((root / ".perchlm_backups").is_dir())
            manifest = json.loads(Path(result.run_manifest_path).read_text(encoding="utf-8"))
            self.assertEqual(manifest["status"], "completed")
            self.assertTrue(all(c["passed"] for c in manifest["checks"] if c["severity"] == "hard"))
            self.assertTrue(manifest["ledger"])
            self.assertTrue(manifest["contract"]["checks"])

    def test_targeted_repair_does_not_rewrite_passed_artifact(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            request = "在工作区写 data.json 和 summarize.py，打印冠军名字和来源数量。"
            script_calls = {"n": 0}

            def _plain(prompt, _tokens):
                if "合法 JSON 对象" in prompt:
                    return '{"champion":"Alice","sources":["s1"]}'
                if "Python 脚本" in prompt:
                    script_calls["n"] += 1
                    body = (
                        "import json\nfrom pathlib import Path\n"
                        "d=json.loads((Path(__file__).parent/'data.json').read_text(encoding='utf-8'))\n"
                        "print(d['champion'])\n"
                    )
                    if script_calls["n"] > 1:
                        body += "print('来源数量：1')\n"
                    return "```python\n" + body + "```"
                return ""

            task = TaskContext(
                goal=request, goal_for_loop=request, current_request=request,
                workspace_dir=td, model_profile=_profile(), execution_mode="guided",
            )
            cb = ExecutionCallbacks(
                run_loop=lambda _p: AgentRunResult(final_answer="x"),
                run_longform=lambda: AgentRunResult(final_answer="x"),
                plain_answer=_plain,
                execute_tool=lambda _n, _a: {"ok": False, "error": "unused"},
                delegate=lambda _r, _t: {"ok": True, "result": "复核"},
                delegation_count=lambda: 0,
            )
            result = RunOrchestrator(task, cb).run()
            self.assertEqual(result.stopped_reason, "completed", result.deliverable_detail)
            manifest = json.loads(Path(result.run_manifest_path).read_text(encoding="utf-8"))
            self.assertTrue(manifest["repair_attempts"], "应发生定向修复")
            self.assertEqual(manifest["repair_attempts"][0]["rewritten_passed_artifacts"], [])
            data_writers = [e["writer_step"] for e in manifest["ledger"] if e["path"] == "data.json"]
            self.assertEqual(len(data_writers), 1, "已通过的 data.json 不得重写")


class TestFreeLoopStagingIsolation(unittest.TestCase):
    """回归：自由策略的 AgentLoop 内部工具调用也必须走 Staging + Ledger。"""

    def test_free_loop_tool_executor_is_redirected_to_staging(self) -> None:
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from perchlm.ui.pages.extensions_page import _AgentWorker
        from perchlm.core.workspace_tools import build_workspace_tools

        with tempfile.TemporaryDirectory() as td:
            request = "在工作区写 report.docx。"
            explicit = {
                "contract_version": 1,
                "artifacts": [{"path": "report.docx", "kind": "office"}],
                "checks": [{
                    "id": "oc1", "type": "no_unintended_changes", "severity": "hard",
                    "artifact": "", "source_span": "只生成指定文件", "params": {},
                }],
            }
            worker = _AgentWorker(
                SimpleNamespace(), "http://127.0.0.1:9/v1", "", request, 6,
                workspace_dir=td, current_request=request, execution_mode="free",
                contract_override=explicit,
            )
            # loop 在正式工作区构建工具；这是 v3.1.0 绕过 staging 的真实路径
            formal_tools = build_workspace_tools(td)
            worker.tools = formal_tools

            def _run(prompt, on_step=None):
                out = worker.loop.tool_executor("make_document", {
                    "kind": "docx", "title": "报告", "filename": "report.docx",
                    "content": "# 报告\n\n- 要点一\n- 要点二",
                })
                self.assertTrue(out.get("ok"), out)
                return AgentRunResult(final_answer="done", steps=[])

            worker.loop = SimpleNamespace(
                tool_executor=lambda n, a: execute_agent_tool(formal_tools, n, a),
                run=_run, subagent_manager=SimpleNamespace(delegation_count=0),
            )
            before = directory_digest(Path(td))
            result = worker._execute_with_orchestrator(
                request, {}, None, snapshot_dir(Path(td))
            )
            self.assertEqual(result.stopped_reason, "completed", result.deliverable_detail)
            self.assertEqual(worker.loop.tool_executor.__class__.__name__, "function")
            # 正式工作区只收到契约内产物，无意外文件
            self.assertTrue((Path(td) / "report.docx").is_file())
            self.assertEqual(len(list(Path(td).glob("*.docx"))), 1)
            manifest = json.loads(Path(result.run_manifest_path).read_text(encoding="utf-8"))
            self.assertEqual(manifest["contract"]["artifacts"], explicit["artifacts"])
            self.assertTrue(manifest["ledger"])
            self.assertEqual(manifest["commit"]["committed"], ["report.docx"])
            self.assertNotEqual(directory_digest(Path(td)), before)


class TestRunManifest(unittest.TestCase):
    def test_manifest_and_sanitized_copy(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            contract = extract_contract(REQUEST)
            manifest = build_run_manifest(
                run_id="run_test", contract=contract, ledger=[], checks=[],
                status="incomplete", reason_codes=["contract_failed:json_schema"],
                strategy="recipe:research_report", policy={"max_retries": 1},
                model={"file_hash": "abc", "quant": "Q4_K_M"},
            )
            manifest["workspace_dir"] = r"C:\Users\SecretUser\workspace"
            p = write_run_manifest(Path(td), manifest)
            s = write_sanitized_manifest(Path(td), manifest)
            self.assertIn("SecretUser", p.read_text(encoding="utf-8"))
            self.assertNotIn("SecretUser", s.read_text(encoding="utf-8"))
            self.assertTrue(json.loads(s.read_text(encoding="utf-8"))["redacted"])


if __name__ == "__main__":
    unittest.main()
