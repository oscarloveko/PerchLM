"""第七轮回归：模型库实际启动的上下文（如 -c 2048）必须约束对话页/扩展页的智能体预算。"""

from __future__ import annotations

import unittest
from pathlib import Path
from types import SimpleNamespace

from perchlm.core.model_capabilities import (
    detect_model_capabilities,
    plan_context_budget,
    resolve_agent_budget,
)
from perchlm.core.tool_agent import LocalAgentModel

ROOT = Path(__file__).resolve().parents[1]
CAPS_7B = detect_model_capabilities(model_name="Qwen2.5-7B-Instruct-Q4_K_M.gguf", use_gguf=False)


class TestRuntimeBudgetBounds(unittest.TestCase):
    def test_low_hardware_context_reduces_prompt_budget(self) -> None:
        # 模拟显存紧：硬件推荐上下文只有 2048（启动参数 -c 2048）
        budget = plan_context_budget(CAPS_7B, hardware_context=2048)
        self.assertEqual(budget.context_size, 2048)
        self.assertLessEqual(budget.prompt_chars, 2500)
        self.assertGreaterEqual(budget.prompt_chars, 1200)
        self.assertLessEqual(budget.max_tokens, 512)

    def test_resolve_agent_budget_clamps_to_running_limits(self) -> None:
        budget = resolve_agent_budget(
            CAPS_7B,
            runtime_context_size=2048,
            runtime_prompt_budget=2304,
            runtime_max_output_tokens=512,
        )
        self.assertEqual(budget.context_size, 2048)
        self.assertLessEqual(budget.prompt_chars, 2304)
        self.assertLessEqual(budget.max_tokens, 512)
        # 没有运行期约束时，仍是按模型标称预算
        big = resolve_agent_budget(CAPS_7B)
        self.assertGreater(big.prompt_chars, 5200)

    def test_agent_model_accepts_small_prompt_budget(self) -> None:
        model = LocalAgentModel(
            "http://127.0.0.1:11435/v1", "k", [], strict_json=True, max_prompt_chars=2304
        )
        self.assertEqual(model.max_prompt_chars, 2304)
        system = model._build_model_messages([{"role": "user", "content": "你好"}])[0]["content"]
        # 不能再被 2500 下限抬回去，也不能是 12000 的旧预算
        self.assertLessEqual(len(system), 2500)

    def test_library_remembers_and_clears_runtime_budget(self) -> None:
        from perchlm.ui.pages.library_page import LibraryPage

        stub = SimpleNamespace(config=SimpleNamespace())
        cfg = SimpleNamespace(context_size=2048, prompt_char_budget=2304, max_output_tokens=512)
        LibraryPage._remember_runtime_budget(stub, cfg)
        self.assertEqual(stub.config.runtime_context_size, 2048)
        self.assertEqual(stub.config.runtime_prompt_budget, 2304)
        self.assertEqual(stub.config.runtime_max_output_tokens, 512)
        LibraryPage._clear_runtime_budget(stub)
        self.assertEqual(stub.config.runtime_context_size, 0)
        self.assertEqual(stub.config.runtime_prompt_budget, 0)

    def test_chat_and_extensions_read_runtime_budget(self) -> None:
        chat = (ROOT / "perchlm" / "ui" / "pages" / "chat_page.py").read_text(encoding="utf-8")
        ext = (ROOT / "perchlm" / "ui" / "pages" / "extensions_page.py").read_text(encoding="utf-8")
        lib = (ROOT / "perchlm" / "ui" / "pages" / "library_page.py").read_text(encoding="utf-8")
        self.assertIn("resolve_agent_budget(", chat)
        self.assertIn("runtime_prompt_budget", chat)
        self.assertIn("resolve_agent_budget(", ext)
        self.assertIn("runtime_max_output_tokens", ext)
        self.assertIn("_remember_runtime_budget", lib)

    def test_400_compress_floor_does_not_grow_prompt(self) -> None:
        src = (ROOT / "perchlm" / "core" / "tool_agent.py").read_text(encoding="utf-8")
        self.assertNotIn("max(3200, self.max_prompt_chars - 1500)", src)
        self.assertIn("max(1200, self.max_prompt_chars - 1500)", src)


if __name__ == "__main__":
    unittest.main()
