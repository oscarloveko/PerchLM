"""v4.2.2 四问题修复回归测试（防止 292 项全绿但功能死的同类回归）。

覆盖：
- test_anchor_url_scheme_*：Kit 卡片按钮的 QUrl("retry_same:1") 无 scheme 归一化
- test_run_details_*：运行详情可见区清洗 + Markdown 渲染
- test_file_card_*：已提交产物出卡 / 失败不出卡 / 多文件 / 执行中禁用失败卡
- test_attach_committed_*：已提交产物标记补齐与暂存路径换正式路径
- test_drawer_scroll_*：高级抽屉滚动归零

离屏运行：QT_QPA_PLATFORM=offscreen py -3.12 -m unittest tests.test_v422_fix_regressions
"""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QUrl
from PySide6.QtWidgets import QApplication, QDoubleSpinBox, QScrollArea, QVBoxLayout, QWidget

from perchlm.ui.pages import chat_message_rendering as cmr
from perchlm.ui.pages.chat_page import ChatPage

_APP = QApplication.instance() or QApplication([])


class _AnchorDummy:
    """只提供 _on_chat_anchor_clicked 需要的最小状态。"""

    def __init__(self, content: str = ""):
        self.calls: list = []
        self._run_details_expanded: set = set()
        self.chat_display = SimpleNamespace(scrollToAnchor=lambda a: self.calls.append(("scroll", a)))
        self._session = SimpleNamespace(
            session_id="s1",
            messages=[SimpleNamespace(content=content, warning="", role="assistant")],
        )

    def _get_session(self):
        return self._session

    def _render_chat(self):
        self.calls.append(("render",))

    def _retry_from_message(self, idx, *, simplified=False):
        self.calls.append(("retry", idx, simplified))


class AnchorUrlSchemeTest(unittest.TestCase):
    """防：QUrl("retry_same:1") scheme 为空导致所有卡片/锚点分支静默落空。"""

    def test_anchor_url_scheme_retry_simple(self):
        d = _AnchorDummy()
        ChatPage._on_chat_anchor_clicked(d, QUrl("retry_simple:3"))
        self.assertIn(("retry", 3, True), d.calls)

    def test_anchor_url_scheme_retry_same(self):
        d = _AnchorDummy()
        ChatPage._on_chat_anchor_clicked(d, QUrl("retry_same:4"))
        self.assertIn(("retry", 4, False), d.calls)

    def test_anchor_url_scheme_details(self):
        d = _AnchorDummy()
        ChatPage._on_chat_anchor_clicked(d, QUrl("details:0"))
        _APP.processEvents()
        key = ("s1", 0)
        self.assertIn(key, d._run_details_expanded)
        self.assertIn(("scroll", "rundetails-0"), d.calls)

    def test_anchor_url_scheme_openfile(self):
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "报告.docx"
            f.write_bytes(b"PK test")
            d = _AnchorDummy(content=f"【已生成文件】{f}")
            opened = []
            import perchlm.ui.pages.chat_page as chp

            with mock.patch.object(chp.QDesktopServices, "openUrl", side_effect=lambda u: opened.append(u.toLocalFile()) or True):
                ChatPage._on_chat_anchor_clicked(d, QUrl("openfile:0:0"))
            self.assertTrue(opened and Path(opened[-1]).name == "报告.docx")

    def test_anchor_url_scheme_openfolder(self):
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "报告.docx"
            f.write_bytes(b"PK test")
            d = _AnchorDummy(content=f"【已生成文件】{f}")
            seen = []
            import perchlm.ui.pages.file_actions as fa

            with mock.patch.object(fa, "reveal_in_explorer", side_effect=lambda p: seen.append(str(Path(p))) or True):
                ChatPage._on_chat_anchor_clicked(d, QUrl("openfolder:0:0"))
            self.assertTrue(seen and Path(seen[-1]) == f)

    def test_anchor_url_scheme_openwith(self):
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "报告.docx"
            f.write_bytes(b"PK test")
            d = _AnchorDummy(content=f"【已生成文件】{f}")
            seen = []
            import perchlm.ui.pages.file_actions as fa

            with mock.patch.object(fa, "open_with_dialog", side_effect=lambda p: seen.append(str(Path(p))) or True):
                ChatPage._on_chat_anchor_clicked(d, QUrl("openwith:0:0"))
            self.assertTrue(seen and Path(seen[-1]) == f)

    def test_anchor_url_scheme_missing_file_message(self):
        d = _AnchorDummy(content="【已生成文件】" + str(Path(tempfile.gettempdir()) / "perchlm_no_such_file_12345.docx"))
        infos = []
        import perchlm.ui.pages.chat_page as chp

        with mock.patch.object(chp.QMessageBox, "information", side_effect=lambda *a, **k: infos.append(a) or chp.QMessageBox.StandardButton.Ok):
            ChatPage._on_chat_anchor_clicked(d, QUrl("openfile:0:0"))
        self.assertTrue(infos and "文件已不在原位置" in str(infos[-1]))


class RunDetailsSanitizeTest(unittest.TestCase):
    """防：运行详情展开后再次暴露 C:\\Users 路径 / incomplete 状态词 / 未渲染的 **。"""

    def test_run_details_strips_paths_and_status_codes(self):
        raw = (
            "⚙ 任务未通过最终验收：正文未体现本轮主题。任务标记 incomplete，\n"
            "暂存路径：C:\\Users\\HP\\.perchlm\\runs\\run_1\\staging\n"
            "结束原因：incomplete\n"
            "**进球数**：梅西 800+\n"
        )
        text = cmr.sanitize_visible_text(raw)
        html = cmr.render_run_details_html(raw)
        self.assertNotIn("C:\\Users", html)
        self.assertNotIn("incomplete", html)
        self.assertNotIn("completed", html)
        self.assertNotIn("**", html)
        self.assertIn("<b>进球数</b>", html)
        self.assertIn("未完成", html)
        self.assertIn("未体现本轮主题", text)

    def test_raw_log_only_in_copy_source(self):
        # 「复制运行详情」复制的是未清洗的原始 content（handler 里 QApplication.clipboard().setText(s.messages[idx].content)）
        raw = "暂存路径：C:\\Users\\HP\\.perchlm\\runs\\run_1\\staging\n结束原因：incomplete"
        self.assertIn("C:\\Users", raw)
        self.assertNotIn("C:\\Users", cmr.render_run_details_html(raw))

    def test_advanced_mode_warning_is_humanized_too(self):
        """防：高级模式消息区警告仍露 incomplete 原文/完整路径。"""
        warning = "工作区交付检查未通过：任务标记 incomplete；暂存路径：C:\\Users\\HP\\.perchlm\\runs\\run_1\\staging"
        out = cmr.humanize_visible_text(warning)
        self.assertNotIn("incomplete", out)
        self.assertIn("未完成", out)
        self.assertNotIn("C:\\Users", out)


class _RenderingHarness(QWidget, cmr.ChatMessageRenderingMixin):
    def __init__(self):
        super().__init__()
        self.kit_result_strip = QWidget(self)
        from perchlm.ui.components import StepBar

        self.kit_steps = StepBar()
        lay = QVBoxLayout(self)
        self.kit_file_slot = QVBoxLayout()
        self.kit_failure_slot = QVBoxLayout()
        lay.addLayout(self.kit_file_slot)
        lay.addLayout(self.kit_failure_slot)
        self._kit_cards: list = []
        self.config = SimpleNamespace(advanced_mode=False)
        self._busy = False

    def _is_busy(self):
        return self._busy


class FileCardDataPathTest(unittest.TestCase):
    """防：已提交产物不出文件卡 / 验收失败轮次冒出文件卡 / 多文件只出第一张。"""

    def _cards(self, h, kind):
        return [c for c in h._kit_cards if type(c).__name__ == kind]

    def test_file_card_appears_for_committed_marker(self):
        h = _RenderingHarness()
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "周报.docx"
            f.write_bytes(b"PK test")
            msg = SimpleNamespace(content=f"正文\n\n【已生成文件】{f}", warning="", role="assistant")
            h._build_kit_cards(SimpleNamespace(messages=[msg]), 0)
            cards = self._cards(h, "FileResultCardEx")
            self.assertEqual(len(cards), 1)
            labels = " ".join(lbl.text() for lbl in cards[0].findChildren(__import__("PySide6.QtWidgets", fromlist=["QLabel"]).QLabel))
            self.assertIn("周报.docx", labels)
            self.assertIn("Word 文档", labels)

    def test_file_card_multiple_files_each_one_card(self):
        h = _RenderingHarness()
        with tempfile.TemporaryDirectory() as td:
            files = []
            for name in ("一.docx", "二.pptx", "三.md"):
                p = Path(td) / name
                p.write_text("x", encoding="utf-8")
                files.append(p)
            content = "正文\n\n" + "\n".join(f"【已生成文件】{p}" for p in files)
            msg = SimpleNamespace(content=content, warning="", role="assistant")
            h._build_kit_cards(SimpleNamespace(messages=[msg]), 0)
            self.assertEqual(len(self._cards(h, "FileResultCardEx")), 3)

    def test_failed_round_has_no_file_cards(self):
        h = _RenderingHarness()
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "未提交.docx"
            f.write_bytes(b"PK test")
            raw = (
                "⚙ 任务未通过最终验收\n══════ 最终回答（主模型）══════\n"
                f"长文工作流未通过验收：正文未体现本轮主题\n【已生成文件】{f}\n结束原因：incomplete"
            )
            msg = SimpleNamespace(content=raw, warning="工作区交付检查未通过：任务标记 incomplete", role="assistant")
            h._build_kit_cards(SimpleNamespace(messages=[msg]), 0)
            self.assertEqual(len(self._cards(h, "FileResultCardEx")), 0)
            self.assertEqual(len(self._cards(h, "FailureCard")), 1)

    def test_failure_card_buttons_disabled_while_busy(self):
        h = _RenderingHarness()
        raw = "══════ 最终回答（主模型）══════\n未通过验收\n结束原因：incomplete"
        msg = SimpleNamespace(content=raw, warning="工作区交付检查未通过：任务标记 incomplete", role="assistant")
        h._busy = True
        h._build_kit_cards(SimpleNamespace(messages=[msg]), 0)
        cards = self._cards(h, "FailureCard")
        self.assertEqual(len(cards), 1)
        self.assertFalse(cards[0].isEnabled())
        # 失败卡原因里的人话状态（不出现英文 incomplete）
        from PySide6.QtWidgets import QLabel

        text = " ".join(lbl.text() for lbl in cards[0].findChildren(QLabel))
        self.assertNotIn("incomplete", text)

    def test_attach_committed_files_adds_markers(self):
        text = cmr.attach_committed_files("这是正文", [r"C:\w\报告.docx", r"C:\w\图表.pptx"])
        paths = cmr.generated_file_paths(text)
        self.assertEqual(len(paths), 2)
        self.assertTrue(text.startswith("这是正文"))

    def test_attach_committed_files_replaces_staging_path(self):
        final = "正文\n\n【已生成文件】C:\\Users\\HP\\.perchlm\\runs\\run_1\\staging\\报告.docx"
        out = cmr.attach_committed_files(final, [r"C:\Users\Example\.perchlm\projects\local_workspace\报告.docx"])
        self.assertIn("local_workspace\\报告.docx", out)
        self.assertNotIn("staging\\报告.docx", out)
        self.assertEqual(out.count("【已生成文件】"), 1)

    def test_attach_committed_files_without_committed_is_unchanged(self):
        self.assertEqual(cmr.attach_committed_files("正文", []), "正文")


class DrawerScrollResetTest(unittest.TestCase):
    """防：高级抽屉重新显示时滚动区不在顶部，温度 0.70 数值框被裁上半。"""

    def test_drawer_scroll_reset_to_top(self):
        host = QWidget()
        lay = QVBoxLayout(host)
        area = QScrollArea(host)
        area.setWidgetResizable(True)
        area.setFixedHeight(160)
        body = QWidget()
        blay = QVBoxLayout(body)
        for _ in range(12):
            filler = QWidget()
            filler.setFixedHeight(30)
            blay.addWidget(filler)
        spin = QDoubleSpinBox()
        blay.addWidget(spin)
        area.setWidget(body)
        lay.addWidget(area)
        host.show()
        _APP.processEvents()
        bar = area.verticalScrollBar()
        self.assertGreater(bar.maximum(), 0)
        bar.setValue(bar.maximum())
        self.assertGreater(bar.value(), 0)
        ChatPage._reset_drawer_scroll(SimpleNamespace(kit_drawer=SimpleNamespace(
            temperature=spin, findChildren=lambda cls: [area] if cls is QScrollArea else [],
        )))
        self.assertEqual(bar.value(), 0)
        host.close()


class DrawerFileOutputMappingTest(unittest.TestCase):
    """防：抽屉「文件输出：自动生成 Word/PPT/报告」被映射成“只显示文字”，导致生成 Word 却没文件卡。"""

    def _combo(self):
        from PySide6.QtWidgets import QComboBox

        cb = QComboBox()
        cb.addItem("自动识别（说 Word / PPT 就生成）", "auto")
        cb.addItem("只显示文字（不自动生成文件）", "")
        cb.addItem("回答后自动生成 Word 报告 (.docx)", "docx")
        cb.addItem("回答后自动生成 PPT 演示 (.pptx)", "pptx")
        return cb

    def test_drawer_auto_file_output_selects_auto_data(self):
        cb = self._combo()
        dummy = SimpleNamespace(auto_file_cb=cb, _KIT_SPIN_MAP=ChatPage._KIT_SPIN_MAP)
        ChatPage._on_kit_param(dummy, "file_output", "自动生成 Word/PPT/报告")
        self.assertEqual(cb.currentData(), "auto")

    def test_drawer_text_only_selects_empty_data(self):
        cb = self._combo()
        cb.setCurrentIndex(cb.findData("auto"))
        dummy = SimpleNamespace(auto_file_cb=cb, _KIT_SPIN_MAP=ChatPage._KIT_SPIN_MAP)
        ChatPage._on_kit_param(dummy, "file_output", "只显示文字")
        # Qt 把空 data 存成 None，按“空 data”语义判断并确认是第 2 项（只显示文字）
        self.assertEqual(str(cb.currentData() or ""), "")
        self.assertIn("只显示文字", cb.currentText())


if __name__ == "__main__":
    unittest.main()
