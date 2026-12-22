"""第七轮补充：项目模式 completed 前必须验收用户点名的文件与脚本运行。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from perchlm.core.workspace_acceptance import (
    build_workspace_repair_prompt,
    evaluate_workspace_deliverables,
    requested_workspace_files,
    snapshot_workspace_files,
)

REQUEST = """联网搜索：2026年温网女单冠军是谁、她多大年纪、来自哪个国家。
在工作区写 data.json，记录冠军、冠军年龄、冠军国籍和来源。
写 summarize.py：只用标准库读取 data.json，打印冠军、亚军、决赛大比分和来源数量，再把同样内容写入 README.md（包含“运行结果”）。
运行 summarize.py，确认成功退出且输出含冠军名字。
来源链接：https://www.baidu.com/link?url=abc 不要把这个网址里的 .com 当文件。
"""


class TestWorkspaceDeliverableGate(unittest.TestCase):
    def test_requested_files_extracted_in_order(self) -> None:
        names = requested_workspace_files(REQUEST)
        self.assertEqual([n.lower() for n in names], ["data.json", "summarize.py", "readme.md"])

    def test_partial_completion_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "data.json").write_text('{"champion": "旧"}', encoding="utf-8")
            (root / "summarize.py").write_text("# 旧脚本", encoding="utf-8")
            before = snapshot_workspace_files(root)
            # 本轮只更新 data.json（对应温网女单截图：只写对了 data.json）
            (root / "data.json").write_text('{"champion": "诺斯科娃"}', encoding="utf-8")
            gate = evaluate_workspace_deliverables(root, REQUEST, before, [])
            self.assertFalse(gate["ok"])
            self.assertIn("README.md", gate["missing"])
            self.assertIn("summarize.py", gate["unchanged"])
            self.assertIn("summarize.py", gate["unrun"])
            self.assertIn("README.md", gate["detail"])

    def test_updated_files_and_successful_script_pass(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "data.json").write_text('{"champion": "旧"}', encoding="utf-8")
            (root / "summarize.py").write_text("# 旧脚本", encoding="utf-8")
            before = snapshot_workspace_files(root)
            (root / "data.json").write_text('{"champion": "诺斯科娃", "age": 21}', encoding="utf-8")
            (root / "summarize.py").write_text("print('诺斯科娃')", encoding="utf-8")
            (root / "README.md").write_text("运行结果：诺斯科娃", encoding="utf-8")
            steps = [SimpleNamespace(tool_name="run_python_file", ok=True)]
            gate = evaluate_workspace_deliverables(root, REQUEST, before, steps)
            self.assertTrue(gate["ok"], gate)
            self.assertEqual(gate["detail"], "")

    def test_updated_files_without_running_script_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            before = snapshot_workspace_files(root)
            (root / "data.json").write_text("{}", encoding="utf-8")
            (root / "summarize.py").write_text("print('x')", encoding="utf-8")
            (root / "README.md").write_text("x", encoding="utf-8")
            failed_step = [SimpleNamespace(tool_name="run_python_file", ok=False)]
            gate = evaluate_workspace_deliverables(root, REQUEST, before, failed_step)
            self.assertFalse(gate["ok"])
            self.assertEqual(gate["unrun"], ["summarize.py"])

    def test_no_named_files_skips_gate(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            gate = evaluate_workspace_deliverables(Path(td), "帮我写一句问候语", {}, [])
            self.assertTrue(gate["ok"])
            self.assertEqual(gate["required"], [])

    def test_repair_prompt_contains_detail_and_files(self) -> None:
        check = {
            "detail": "缺少文件：README.md；未成功运行脚本：summarize.py",
            "required": ["data.json", "summarize.py", "README.md"],
            "request": REQUEST,
        }
        prompt = build_workspace_repair_prompt(check)
        self.assertIn("README.md", prompt)
        self.assertIn("run_python_file", prompt)
        self.assertIn("不要再委派给子模型", prompt)

    def test_worker_and_chat_wire_the_gate(self) -> None:
        root = Path(__file__).resolve().parents[1]
        ext = (root / "perchlm" / "ui" / "pages" / "extensions_page.py").read_text(encoding="utf-8")
        orchestrator = (root / "perchlm" / "core" / "agent_execution.py").read_text(encoding="utf-8")
        chat = (root / "perchlm" / "ui" / "pages" / "chat_page.py").read_text(encoding="utf-8")
        self.assertIn("snapshot_workspace_files(self.workspace_dir)", ext)
        self.assertIn("RunOrchestrator(", ext)
        # v4.0.0：旧指纹验收升级为 DeliveryContract + Staging + 定向修复
        self.assertIn("evaluate_contract(", orchestrator)
        self.assertIn('result.stopped_reason = "incomplete"', orchestrator)
        self.assertIn("hard_checks_passed(checks)", orchestrator)
        self.assertIn("工作区交付检查", orchestrator)
        self.assertIn('elif reason == "incomplete":', chat)


if __name__ == "__main__":
    unittest.main()
