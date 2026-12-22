"""第七轮补充：模型重复同一工具调用时，先提醒两次让它推进，而不是立刻 repeated_tool_call。"""

from __future__ import annotations

import unittest

from extensions.agent.loop import AgentLoop


class TestRepeatedCallNudge(unittest.TestCase):
    def test_duplicate_call_gets_nudge_then_model_finishes(self) -> None:
        seen_messages = []

        def _model(messages):
            seen_messages.append(list(messages))
            call = {"thought": "再委派一次", "tool_call": {"name": "kb_search", "arguments": {"query": "x"}}}
            if len(seen_messages) <= 2:
                return call
            # 第二次重复后，模型看到了系统提醒，改走收尾
            self.assertIn("不要再次重复调用", messages[-1]["content"])
            return {"thought": "够了", "content": "最终答案：真实结果"}

        calls = {"n": 0}

        def _executor(_name, _args):
            calls["n"] += 1
            return {"ok": True, "result": "真实结果"}

        loop = AgentLoop(_model, _executor, max_steps=8)
        result = loop.run("查一下并完成任务")
        self.assertEqual(calls["n"], 1)  # 重复的调用没有真的再执行
        self.assertEqual(result.stopped_reason, "completed")
        self.assertIn("最终答案", result.final_answer)
        self.assertIn("不要再次重复调用", seen_messages[2][-1]["content"])

    def test_stuck_model_still_stops_after_two_nudges(self) -> None:
        def _model(_messages):
            return {"thought": "再查一次", "tool_call": {"name": "kb_search", "arguments": {"query": "x"}}}

        calls = {"n": 0}

        def _executor(_name, _args):
            calls["n"] += 1
            return {"ok": True, "result": "真实结果"}

        loop = AgentLoop(_model, _executor, max_steps=8)
        result = loop.run("查一下")
        self.assertEqual(calls["n"], 1)
        self.assertEqual(result.stopped_reason, "repeated_tool_call")
        self.assertIn("真实结果", result.final_answer)


if __name__ == "__main__":
    unittest.main()
