"""本地项目工作区工具测试。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from perchlm.core.workspace_tools import build_workspace_tools


class TestWorkspaceTools(unittest.TestCase):
    def test_read_write_list_and_path_escape_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tools = {tool.name: tool for tool in build_workspace_tools(td)}
            for name in (
                "list_workspace",
                "read_file",
                "write_file",
                "run_python_file",
                "make_presentation",
                "make_document",
            ):
                self.assertIn(name, tools)
            result = tools["write_file"].handler(
                {"path": "src/hello.py", "content": "print('hello workspace')\n"}
            )
            self.assertTrue(result["ok"], result)
            self.assertTrue((Path(td) / "src" / "hello.py").exists())
            read = tools["read_file"].handler({"path": "src/hello.py"})
            self.assertTrue(read["ok"])
            self.assertIn("hello workspace", read["result"])
            listing = tools["list_workspace"].handler({})
            self.assertIn("src/", listing["result"])
            listing = tools["list_workspace"].handler({"path": "src"})
            self.assertIn("src/hello.py", listing["result"])
            with self.assertRaises(ValueError):
                tools["write_file"].handler(
                    {"path": "../outside.txt", "content": "must not write"}
                )
            self.assertFalse((Path(td).parent / "outside.txt").exists())

    def test_run_python_and_generate_pptx_docx_in_workspace(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tools = {tool.name: tool for tool in build_workspace_tools(td)}
            tools["write_file"].handler(
                {"path": "check.py", "content": "print('python-tool-ok')\n"}
            )
            run = tools["run_python_file"].handler({"path": "check.py"})
            self.assertTrue(run["ok"], run)
            self.assertIn("exit_code=0", run["result"])
            self.assertIn("python-tool-ok", run["result"])

            made_ppt = tools["make_presentation"].handler(
                {
                    "title": "项目汇报",
                    "filename": "项目汇报",
                    "content": "# 项目汇报\n\n## 第1页：背景\n- 本地模型\n- 工作区工具\n\n## 第2页：结论\n- 完成",
                }
            )
            self.assertTrue(made_ppt["ok"], made_ppt)
            # v4.0.0：显式 filename 生成精确文件名（契约产物可命中），不再追加时间戳
            ppt = Path(td) / "项目汇报.pptx"
            self.assertTrue(ppt.is_file(), list(Path(td).glob("*.pptx")))
            self.assertGreater(ppt.stat().st_size, 0)
            from pptx import Presentation

            prs = Presentation(str(ppt))
            self.assertEqual(len(prs.slides), 3)

            made_doc = tools["make_document"].handler(
                {"kind": "docx", "title": "总结", "content": "# 总结\n\n- 已生成报告"}
            )
            self.assertTrue(made_doc["ok"], made_doc)
            self.assertTrue(list(Path(td).glob("总结_*.docx")))


if __name__ == "__main__":
    unittest.main()
