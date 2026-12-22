"""v3.0.2 第三轮回归：屏幕限幅纯函数 + 项目模式长文仍走阶段机并落盘工作区。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from perchlm.core.conversation_state import build_request_scope
from perchlm.core.response_contract import (
    infer_deliverable_kind,
    is_longform_request,
    should_use_longform,
)
from perchlm.ui.layout_utils import clamp_size


class TestClampSize(unittest.TestCase):
    def test_typical_screens(self) -> None:
        # 2560×1600 @150%（逻辑 1707×1067）：首选尺寸原样放得下
        self.assertEqual(clamp_size(1707, 1067, 1320, 840, 960, 600), (1320, 840))
        # 1920×1080 @100%：同样放得下
        self.assertEqual(clamp_size(1920, 1080, 1320, 840, 960, 600), (1320, 840))
        # 1366×768 @100%（可用区 1366×728）：按 0.92 限幅
        self.assertEqual(clamp_size(1366, 728, 1320, 840, 960, 600), (1256, 669))

    def test_small_or_high_dpi_screen_never_exceeds_available(self) -> None:
        # 1366×768 @150%：逻辑可用区只有约 911×512，写死 1320×840 会把标题栏顶出屏幕
        w, h = clamp_size(911, 512, 1320, 840, 960, 600)
        self.assertEqual((w, h), (838, 471))
        self.assertLessEqual(w, 911)
        self.assertLessEqual(h, 512)
        # 最小尺寸也要让步，不能把窗口撑出可用区
        for aw, ah in ((911, 512), (800, 450), (640, 360), (320, 240)):
            for pref in ((1320, 840), (2000, 1400), (100, 100)):
                w, h = clamp_size(aw, ah, pref[0], pref[1], 960, 600)
                self.assertGreaterEqual(w, 1)
                self.assertGreaterEqual(h, 1)
                self.assertLessEqual(w, aw)
                self.assertLessEqual(h, ah)

    def test_degenerate_inputs(self) -> None:
        self.assertEqual(clamp_size(0, 0, 1320, 840, 960, 600), (1, 1))
        w, h = clamp_size(None, None, None, None)
        self.assertEqual((w, h), (1, 1))
        # 高度超过 700*0.92=644 时限幅到 644
        self.assertEqual(clamp_size(1000, 700, 900, 650), (900, 644))


class TestLongformRoutingWithWorkspace(unittest.TestCase):
    LONGFORM = "写一篇关于月球基地建设方案的文章，不少于500字"
    SHORT = "帮我写一个 python 冒泡排序函数"

    def test_project_mode_still_uses_stage_machine(self) -> None:
        self.assertTrue(is_longform_request(self.LONGFORM))
        self.assertTrue(should_use_longform(self.LONGFORM))
        self.assertTrue(should_use_longform(self.LONGFORM, workspace_dir="C:/tmp/workspace"))
        self.assertFalse(should_use_longform(self.SHORT, workspace_dir="C:/tmp/workspace"))
        self.assertEqual(should_use_longform("", workspace_dir="C:/tmp"), False)

    def test_deliverable_kind(self) -> None:
        self.assertEqual(infer_deliverable_kind("做一份关于海洋塑料的PPT"), "pptx")
        self.assertEqual(infer_deliverable_kind("写一篇关于月球基地的文章"), "docx")
        self.assertEqual(infer_deliverable_kind("写800字以上关于垃圾分类的内容"), "md")
        # 显式格式优先
        self.assertEqual(infer_deliverable_kind("写一篇关于月球基地的文章", file_format="txt"), "txt")
        self.assertEqual(infer_deliverable_kind("做PPT", file_format="docx"), "docx")
        self.assertEqual(infer_deliverable_kind("", file_format="unknown"), "md")


class TestWorkspaceDelivery(unittest.TestCase):
    def _worker(self, workspace: str):
        from perchlm.ui.pages.extensions_page import _AgentWorker

        return _AgentWorker(
            SimpleNamespace(),
            "http://127.0.0.1:1/v1",
            "",
            "写一篇关于月球基地建设方案的文章，不少于500字",
            3,
            workspace_dir=workspace,
        )

    def test_longform_file_saved_into_workspace_without_overwrite(self) -> None:
        body = "月球基地建设方案需要从能源、生命保障与运输三个方面分阶段推进。" * 30
        content = "# 月球基地建设方案\n\n" + body
        scope = build_request_scope("写一篇关于月球基地建设方案的文章，不少于500字", [])
        self.assertGreaterEqual(scope.min_chars, 500)
        with tempfile.TemporaryDirectory() as tmp:
            worker = self._worker(tmp)
            path1 = worker._save_longform_to_workspace(content, scope)
            path2 = worker._save_longform_to_workspace(content, scope)
            self.assertTrue(path1.is_file())
            self.assertEqual(path1.parent.resolve(), Path(tmp).resolve())
            self.assertEqual(path1.suffix, ".docx")
            self.assertNotEqual(path1, path2)
            self.assertTrue(path2.is_file())
            # 直接传给阶段机的参数：主题与字数来自本轮 scope
            self.assertEqual(worker.current_request, "写一篇关于月球基地建设方案的文章，不少于500字")

    def test_longform_workflow_delivers_file_into_workspace(self) -> None:
        """阶段机成功收尾后，最终回答里带上工作区文件路径（项目模式 P0-2）。"""
        body = "月球基地建设方案需要从能源、生命保障与运输三个方面分阶段推进。" * 30
        content = "# 月球基地建设方案\n\n" + body
        with tempfile.TemporaryDirectory() as tmp:
            worker = self._worker(tmp)
            worker.loop = SimpleNamespace(subagent_manager=None)
            worker._plain_model_answer = lambda *args, **kwargs: content
            result = worker._run_longform_workflow({}, False)
            self.assertEqual(result.stopped_reason, "completed")
            self.assertIn("【已生成文件】", result.final_answer)
            files = list(Path(tmp).glob("*.docx"))
            self.assertEqual(len(files), 1, files)
            self.assertIn(str(files[0]), result.final_answer)


if __name__ == "__main__":
    unittest.main()
