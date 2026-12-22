"""换模型专项回归（P2-9 / P1-5）：不同模型上下文不能固定同一预算。"""

from __future__ import annotations

import io
import struct
import tempfile
import unittest
from pathlib import Path

from perchlm.core.inference import BackendType, InferenceLaunchConfig, InferenceScheduler, ModelFormat
from perchlm.core.model_capabilities import (
    build_fallback_chain,
    detect_model_capabilities,
    plan_context_budget,
)
from perchlm.core.tool_agent import LocalAgentModel


def _gguf(path: Path, ctx: int, name: str) -> None:
    buf = io.BytesIO()
    buf.write(b"GGUF")
    buf.write(struct.pack("<I", 2))
    buf.write(struct.pack("<Q", 0))
    kv = {"general.architecture": "qwen2", "general.name": name, "qwen2.context_length": ctx}
    buf.write(struct.pack("<Q", len(kv)))
    for key, value in kv.items():
        kb = key.encode()
        buf.write(struct.pack("<Q", len(kb)))
        buf.write(kb)
        if isinstance(value, str):
            vb = value.encode()
            buf.write(struct.pack("<I", 8))
            buf.write(struct.pack("<Q", len(vb)))
            buf.write(vb)
        else:
            buf.write(struct.pack("<I", 4))
            buf.write(struct.pack("<I", value))
    path.write_bytes(buf.getvalue())


class _Card:
    def __init__(self, max_context: int) -> None:
        self.max_context = max_context
        self.offload_layers = 12


class TestModelSwitchMatrix(unittest.TestCase):
    def test_switch_between_1_5b_and_7b_updates_budget(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            small = Path(td) / "Qwen2.5-1.5B-Instruct-Q4_K_M.gguf"
            big = Path(td) / "Qwen2.5-7B-Instruct-Q4_K_M.gguf"
            _gguf(small, 32768, "Qwen2.5-1.5B-Instruct")
            _gguf(big, 16384, "Qwen2.5-7B-Instruct")

            cfg_a = InferenceScheduler.apply_hardware_recommendation(
                InferenceLaunchConfig(
                    backend=BackendType.LLAMA_CPP,
                    backend_executable=Path(td) / "llama-server.exe",
                    model_path=small,
                    model_format=ModelFormat.GGUF,
                ),
                _Card(max_context=8192),
            )
            cfg_b = InferenceScheduler.apply_hardware_recommendation(
                InferenceLaunchConfig(
                    backend=BackendType.LLAMA_CPP,
                    backend_executable=Path(td) / "llama-server.exe",
                    model_path=big,
                    model_format=ModelFormat.GGUF,
                ),
                _Card(max_context=8192),
            )
            self.assertEqual(cfg_a.context_size, 8192)
            self.assertEqual(cfg_b.context_size, 8192)
            self.assertGreater(cfg_a.prompt_char_budget, 5200)
            self.assertGreater(cfg_a.max_output_tokens, 768)
            # 换到较小上下文模型（GGUF 声明 8192 的模型）时预算必须跟着降到硬件上限
            mid = Path(td) / "Qwen2.5-3B-Instruct-Q4_K_M.gguf"
            _gguf(mid, 4096, "Qwen2.5-3B-Instruct")
            cfg_c = InferenceScheduler.apply_hardware_recommendation(
                InferenceLaunchConfig(
                    backend=BackendType.LLAMA_CPP,
                    backend_executable=Path(td) / "llama-server.exe",
                    model_path=mid,
                    model_format=ModelFormat.GGUF,
                ),
                _Card(max_context=8192),
            )
            self.assertEqual(cfg_c.context_size, 4096)
            self.assertLess(cfg_c.prompt_char_budget, cfg_a.prompt_char_budget)

    def test_capability_defaults_by_family(self) -> None:
        self.assertEqual(detect_model_capabilities(model_name="Qwen2.5-14B-Instruct").context_length, 32768)
        self.assertEqual(detect_model_capabilities(model_name="Llama-3.2-3B-Instruct").context_length, 8192)
        self.assertTrue(detect_model_capabilities(model_name="Qwen2.5-7B-Instruct").supports_tools)
        self.assertFalse(detect_model_capabilities(model_name="bge-m3-embedding").supports_tools)
        self.assertTrue(detect_model_capabilities(model_name="DeepSeek-R1-Distill-Qwen-7B").reasoning)
        self.assertTrue(detect_model_capabilities(model_name="Qwen2-VL-7B-Instruct").supports_vision)

    def test_prompt_budget_is_respected_by_agent_model(self) -> None:
        model = LocalAgentModel(
            "http://127.0.0.1:11435/v1", "k", [], strict_json=True,
            max_prompt_chars=3000, max_output_tokens=1536,
        )
        messages = [
            {"role": "user", "content": "请写一篇长文：" + "主题内容。" * 800},
            {"role": "assistant", "content": "中间过程" * 400},
            {"role": "user", "content": "继续补充细节" * 300},
        ]
        built = model._build_model_messages(messages)
        self.assertLessEqual(len(built[0]["content"]), 3000)
        self.assertGreater(len(built[0]["content"]), 1000)
        self.assertEqual(model.max_output_tokens, 1536)

    def test_fallback_chain_prefers_existing_other_model(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            primary = Path(td) / "primary.gguf"
            fallback = Path(td) / "fallback.gguf"
            primary.write_bytes(b"x")
            fallback.write_bytes(b"x")
            chain = build_fallback_chain(primary, [str(primary), str(fallback)])
            self.assertEqual(chain, [str(fallback)])
            self.assertTrue(Path(chain[0]).exists())


if __name__ == "__main__":
    unittest.main()
