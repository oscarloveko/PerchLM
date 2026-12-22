"""v4.0.1 真机长文失败回归：主题提取/连接词/被外层 completed 覆盖。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from extensions.agent.loop import AgentRunResult
from perchlm.core.agent_execution import ExecutionCallbacks, RunOrchestrator, TaskContext
from perchlm.core.artifact_ledger import directory_digest
from perchlm.core.conversation_state import extract_turn_constraints
from perchlm.core.response_contract import validate_final_answer
from perchlm.core.search_rules import clean_search_query
from perchlm.core.security_containment import check_import_whitelist


class TestLongformTopicRegression(unittest.TestCase):
    def test_report_request_does_not_leave_ge_in_topic(self) -> None:
        text = "梅西跟c罗谁更强 给我个报告"
        self.assertEqual(clean_search_query(text), "梅西跟c罗谁更强")
        self.assertEqual(extract_turn_constraints(text).topic, "梅西跟c罗谁更强")

    def test_gen_he_compared_with_he_matches_same_anchors(self) -> None:
        topic = extract_turn_constraints("梅西跟c罗谁更强 给我个报告").topic
        result = validate_final_answer(
            "梅西和C罗谁更强？从进球、助攻、荣誉、国家队与职业生涯等维度看，这是长期讨论的话题。",
            expected_topic=topic,
        )
        self.assertTrue(result.topic_ok, result.issues)

    def test_strategy_failure_is_not_overwritten_to_completed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            workspace = root / "workspace"
            workspace.mkdir()
            (workspace / "old.txt").write_text("旧文件", encoding="utf-8")
            before = directory_digest(workspace)
            notices: list = []
            callbacks = ExecutionCallbacks(
                run_loop=lambda _p: AgentRunResult(final_answer="free", stopped_reason="completed"),
                run_longform=lambda: AgentRunResult(
                    final_answer="长文工作流未通过验收：正文未体现本轮主题：梅西跟c罗谁更强",
                    stopped_reason="error",
                ),
                plain_answer=lambda _p, _t: "正文",
                execute_tool=lambda _n, _a: {"ok": False, "error": "unused"},
                delegate=lambda _r, _t: {"ok": True, "result": "复核"},
                delegation_count=lambda: 0,
                emit_notice=notices.append,
            )
            task = TaskContext(
                goal="写报告", goal_for_loop="写报告", current_request="写一份关于梅西跟C罗谁更强的报告",
                workspace_dir=str(workspace), longform=True,
            )
            result = RunOrchestrator(task, callbacks, app_home=root / "app").run()
            self.assertEqual(result.stopped_reason, "incomplete")
            self.assertTrue(result.final_answer.startswith("长文工作流未通过验收"))
            manifest = json.loads(Path(result.run_manifest_path).read_text(encoding="utf-8"))
            self.assertEqual(manifest["status"], "incomplete")
            self.assertFalse(manifest.get("commit"))
            self.assertEqual(directory_digest(workspace), before)
            joined = "\n".join(str(n) for n in notices)
            self.assertNotIn("契约检查全部通过", joined)
            self.assertNotIn("结束原因：completed", joined)

    def test_longform_generated_office_file_is_admitted_not_unintended(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            workspace = root / "workspace"
            workspace.mkdir()
            (workspace / "old.txt").write_text("旧文件", encoding="utf-8")
            holder: dict = {}

            def _longform():
                staging = holder["orch"].staging.staging
                out = staging / "梅西与C罗谁更强.docx"
                out.write_bytes(b"fake-docx-for-admission-test")
                holder["orch"].staging.ledger.record(out, writer_step="longform_workflow")
                return AgentRunResult(final_answer="已生成长文报告", stopped_reason="completed")

            callbacks = ExecutionCallbacks(
                run_loop=lambda _p: AgentRunResult(final_answer="free", stopped_reason="completed"),
                run_longform=_longform,
                plain_answer=lambda _p, _t: "正文",
                execute_tool=lambda _n, _a: {"ok": False, "error": "unused"},
                delegate=lambda _r, _t: {"ok": True, "result": "复核"},
                delegation_count=lambda: 0,
            )
            task = TaskContext(
                goal="写报告", goal_for_loop="写报告", current_request="梅西跟C罗谁更强 给我个报告",
                workspace_dir=str(workspace), longform=True,
            )
            orch = RunOrchestrator(task, callbacks, app_home=root / "app")
            holder["orch"] = orch
            result = orch.run()
            self.assertEqual(result.stopped_reason, "completed", getattr(result, "deliverable_detail", ""))
            self.assertTrue((workspace / "梅西与C罗谁更强.docx").is_file())
            manifest = json.loads(Path(result.run_manifest_path).read_text(encoding="utf-8"))
            self.assertEqual(manifest["status"], "completed")
            self.assertEqual(manifest["commit"]["committed"], ["梅西与C罗谁更强.docx"])
            self.assertIn("梅西与C罗谁更强.docx", [a["path"] for a in manifest["contract"]["artifacts"]])

    def test_whitelisted_data_script_may_open_relative_files(self) -> None:
        check = check_import_whitelist(
            "import csv\nwith open('scores.csv', encoding='utf-8') as f:\n"
            "    print(sum(1 for _ in csv.reader(f)))\n"
        )
        self.assertTrue(check.allowed, check.violations)


if __name__ == "__main__":
    unittest.main()
