"""第六轮回归：子模型把协议 JSON / 截断 JSON 当回答时，不能再当成成功结果交给主模型。"""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from perchlm.core.subagents import subagent_deliverable_text


class TestSubagentDeliverableText(unittest.TestCase):
    def test_valid_json_content_is_extracted(self) -> None:
        raw = json.dumps({"thought": "简短思考", "content": "依据2026年温网资料：辛纳 3-1 兹维列夫。", "verified": True}, ensure_ascii=False)
        self.assertEqual(subagent_deliverable_text(raw), "依据2026年温网资料：辛纳 3-1 兹维列夫。")

    def test_truncated_json_is_rejected(self) -> None:
        raw = '{\n  "thought": "简短思考",\n  "content": "依据2026年温网男单冠军、'
        self.assertEqual(subagent_deliverable_text(raw), "")

    def test_thought_only_json_is_rejected(self) -> None:
        raw = json.dumps({"thought": "简短思考"}, ensure_ascii=False)
        self.assertEqual(subagent_deliverable_text(raw), "")

    def test_tool_call_json_is_rejected(self) -> None:
        raw = json.dumps(
            {"thought": "查一下", "tool_call": {"name": "web_search", "arguments": {"query": "x"}}},
            ensure_ascii=False,
        )
        self.assertEqual(subagent_deliverable_text(raw), "")

    def test_plain_natural_language_is_preserved(self) -> None:
        raw = "复核结论：三条信息一致。依据：温网决赛辛纳 3-1 兹维列夫。"
        self.assertEqual(subagent_deliverable_text(raw), raw)

    def test_placeholder_only_review_is_rejected(self) -> None:
        self.assertEqual(subagent_deliverable_text("最终正文"), "")
        self.assertEqual(subagent_deliverable_text("最终回答"), "")

    def test_text_mentioning_protocol_mid_sentence_is_preserved(self) -> None:
        raw = "我的复核意见是：主模型给的 thought 字段不用管，结论一致。"
        self.assertEqual(subagent_deliverable_text(raw), raw)

    def test_fenced_json_content_is_extracted(self) -> None:
        raw = "```json\n" + json.dumps({"thought": "ok", "content": "正文"}, ensure_ascii=False) + "\n```"
        self.assertEqual(subagent_deliverable_text(raw), "正文")

    def test_run_subagent_uses_the_guard(self) -> None:
        root = Path(__file__).resolve().parents[1]
        text = (root / "perchlm" / "core" / "subagents.py").read_text(encoding="utf-8")
        self.assertIn("answer = subagent_deliverable_text(raw_answer)", text)
        self.assertIn("没有可用的正式回答", text)


if __name__ == "__main__":
    unittest.main()
