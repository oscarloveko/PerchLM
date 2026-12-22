"""v4.1 默认对话页信息层级：模式映射、状态文案、运行摘要的纯函数测试。"""

from __future__ import annotations

import unittest

from perchlm.core.chat_modes import (
    display_status,
    is_failed_status,
    mode_from_options,
    options_for_mode,
    parse_collab_content,
)


class TestChatModesAndStatus(unittest.TestCase):
    def test_three_mode_mappings_are_stable(self) -> None:
        self.assertEqual(mode_from_options(options_for_mode("daily")), "daily")
        self.assertEqual(mode_from_options(options_for_mode("online")), "online")
        self.assertEqual(mode_from_options(options_for_mode("files")), "files")
        self.assertFalse(options_for_mode("online")["deep_think"])
        self.assertEqual(options_for_mode("files")["auto_file"], "auto")

    def test_advanced_toggle_change_becomes_custom(self) -> None:
        opts = options_for_mode("online")
        self.assertEqual(mode_from_options(opts), "online")
        opts["deep_think"] = True
        self.assertEqual(mode_from_options(opts), "custom")
        opts = options_for_mode("daily")
        opts["kb"] = True
        self.assertEqual(mode_from_options(opts), "custom")

    def test_status_labels_are_human_chinese(self) -> None:
        self.assertEqual(display_status("completed"), "已完成")
        self.assertEqual(display_status("incomplete"), "未完成")
        self.assertEqual(display_status("error"), "失败")
        self.assertEqual(display_status("aborted"), "已取消")
        self.assertEqual(display_status("running"), "进行中")
        self.assertTrue(is_failed_status("incomplete"))
        self.assertFalse(is_failed_status("completed"))

    def test_longform_run_content_summarizes_without_internal_codes(self) -> None:
        raw = (
            "🫧 双模型协作启动中\n🔎 联网搜索：某主题\n"
            "⚙ 执行方式：长文固定阶段机\n"
            "主模型 → 通用助手：列提纲\n通用助手 → 主模型（失败，0.0 秒）\n"
            "══════ 最终回答（主模型）══════\n# 某主题报告\n正文内容\n\n【已生成文件】C:\\tmp\\报告.docx\n结束原因：completed"
        )
        parsed = parse_collab_content(raw)
        self.assertTrue(parsed["is_run"])
        self.assertEqual(parsed["status"], "completed")
        self.assertIn("某主题报告", parsed["final"])
        labels = [s["label"] for s in parsed["steps"]]
        self.assertIn("查资料", labels)
        self.assertIn("列提纲（已跳过）", labels)
        self.assertIn("写正文", labels)
        self.assertIn("生成文件", labels)

    def test_normal_answer_is_not_treated_as_run_log(self) -> None:
        parsed = parse_collab_content("这是一个普通回答，没有运行日志。")
        self.assertFalse(parsed["is_run"])
        self.assertEqual(parsed["final"], "这是一个普通回答，没有运行日志。")
if __name__ == "__main__":
    unittest.main()
