"""v4.0.3：通用助手不强制参与长文提纲；生成文件可定位所在位置。"""

from __future__ import annotations

import unittest

from perchlm.core.longform_runner import LongformCallbacks, run_longform_workflow
from perchlm.ui.pages.chat_message_rendering import generated_file_path


class TestOptionalLongformSubagent(unittest.TestCase):
    def test_assistant_is_not_forced_to_outline_short_report(self) -> None:
        calls = {"delegate": 0}
        notices: list = []

        def _delegate(_args):
            calls["delegate"] += 1
            return {"ok": False, "error": "should not be called"}

        result = run_longform_workflow(LongformCallbacks(
            current_request="梅西跟C罗谁更强 给我个报告",
            simple_role="assistant",
            has_simple_agent=True,
            delegate=_delegate,
            emit_notice=notices.append,
            plain_answer=lambda _p, **_kw: "梅西和C罗谁更强？从进球、助攻、荣誉、国家队与职业生涯等维度看，这是长期讨论的话题。",
            workspace_dir="",
        ))
        self.assertEqual(result.stopped_reason, "completed")
        self.assertEqual(calls["delegate"], 0)
        self.assertTrue(any("通用助手不参与本轮长文提纲" in str(n) for n in notices))

    def test_generated_file_path_extracts_last_marker(self) -> None:
        content = "正文\n\n【已生成文件】C:\\tmp\\old.docx\n\n【已生成文件】C:\\tmp\\梅西报告.docx"
        self.assertEqual(generated_file_path(content), r"C:\tmp\梅西报告.docx")
        self.assertEqual(generated_file_path("没有文件"), "")


if __name__ == "__main__":
    unittest.main()
