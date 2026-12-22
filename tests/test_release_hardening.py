"""发布加固相关测试：随机本地 API key、崩溃日志。"""

from __future__ import annotations

import datetime as dt
import io
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import run as run_module
from perchlm.core.chat import (
    BUILTIN_PROMPT_TEMPLATES,
    LEGACY_GENERAL_PROMPT,
    extract_inference_metrics,
    format_inference_metrics,
)
from perchlm.core.config import AppConfig, DEFAULT_API_KEY, migrate_legacy_home
from perchlm.ui.pages.chat_page import ChatPage


class TestReleaseHardening(unittest.TestCase):
    def test_legacy_home_is_migrated_and_paths_rewritten(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            old = base / ".localaibox"
            new = base / ".perchlm"
            (old / "models" / "Qwen").mkdir(parents=True)
            (old / "models" / "Qwen" / "demo.gguf").write_bytes(b"GGUF")
            (old / "config.json").write_text(
                json.dumps(
                    {"download_dir": str(old / "models"), "log_dir": str(old / "logs")},
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            (old / "model_index.json").write_text(
                json.dumps({"models": [{"file_path": str(old / "models" / "Qwen" / "demo.gguf")}]}),
                encoding="utf-8",
            )
            self.assertTrue(migrate_legacy_home(old, new))
            self.assertFalse(old.exists())
            self.assertTrue((new / "models" / "Qwen" / "demo.gguf").exists())
            cfg = json.loads((new / "config.json").read_text(encoding="utf-8"))
            self.assertEqual(cfg["download_dir"], str(new / "models"))
            self.assertEqual(cfg["log_dir"], str(new / "logs"))
            idx = json.loads((new / "model_index.json").read_text(encoding="utf-8"))
            self.assertEqual(
                idx["models"][0]["file_path"],
                str(new / "models" / "Qwen" / "demo.gguf"),
            )
            # 已迁移过时直接跳过
            self.assertFalse(migrate_legacy_home(old, new))

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            old = base / ".localaibox"
            new = base / ".perchlm"
            old.mkdir(parents=True)
            new.mkdir(parents=True)
            (old / "config.json").write_text(
                json.dumps({"download_dir": str(old / "models")}), encoding="utf-8"
            )
            (new / "fresh.txt").write_text("created before migration", encoding="utf-8")
            self.assertTrue(migrate_legacy_home(old, new))
            self.assertFalse(old.exists())
            self.assertTrue((new / ".legacy_migrated").exists())
            self.assertTrue((base / ".perchlm.pre_migrate" / "fresh.txt").exists())
            self.assertTrue((new / "config.json").exists())

    def test_local_api_key_rotates_and_persists(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            config_file = home / "config.json"
            config_file.write_text(
                json.dumps({"api_key": DEFAULT_API_KEY}, ensure_ascii=False), encoding="utf-8"
            )
            with mock.patch.object(AppConfig, "config_path", return_value=config_file):
                loaded = AppConfig.load()
                self.assertNotEqual(loaded.api_key, DEFAULT_API_KEY)
                self.assertGreaterEqual(len(loaded.api_key), 24)
                saved = json.loads(config_file.read_text(encoding="utf-8"))
                self.assertEqual(saved["api_key"], loaded.api_key)
                loaded_again = AppConfig.load()
                self.assertEqual(loaded_again.api_key, saved["api_key"])

            custom_file = home / "custom.json"
            custom_file.write_text(
                json.dumps({"api_key": "my-own-key"}, ensure_ascii=False), encoding="utf-8"
            )
            with mock.patch.object(AppConfig, "config_path", return_value=custom_file):
                preserved = AppConfig.load()
                self.assertEqual(preserved.api_key, "my-own-key")

    def test_inference_metrics_cache_hit_and_tps(self) -> None:
        metrics = extract_inference_metrics(
            {
                "timings": {
                    "cache_n": 27,
                    "prompt_n": 1,
                    "predicted_n": 16,
                    "predicted_per_second": 104.845981,
                    "prompt_per_second": 72.5,
                }
            }
        )
        self.assertEqual(metrics["cache_hit_tokens"], 27)
        self.assertEqual(metrics["prompt_tokens"], 28)
        self.assertEqual(metrics["generated_tokens"], 16)
        self.assertAlmostEqual(metrics["tokens_per_second"], 104.846, places=2)
        text = format_inference_metrics(metrics)
        self.assertIn("缓存命中 96.4%", text)
        self.assertIn("104.8 tok/s", text)

        fallback = extract_inference_metrics(
            {
                "usage": {
                    "prompt_tokens": 20,
                    "completion_tokens": 10,
                    "prompt_tokens_details": {"cached_tokens": 5},
                }
            },
            elapsed_seconds=2.0,
        )
        self.assertEqual(fallback["cache_hit_tokens"], 5)
        self.assertEqual(fallback["prompt_tokens"], 20)
        self.assertEqual(fallback["tokens_per_second"], 5.0)
        self.assertEqual(format_inference_metrics({}), "")

    def test_long_form_requests_override_brevity_rule(self) -> None:
        from perchlm.core.classifier import ANSWER_TEMPLATES, UNIVERSAL_ANSWER_RULES

        self.assertIn("完整输出", ANSWER_TEMPLATES["qa"])
        self.assertIn("按用户要求完整输出", UNIVERSAL_ANSWER_RULES)
        self.assertIn("不受简洁限制", UNIVERSAL_ANSWER_RULES)
        self.assertIn("同一个人/对象", UNIVERSAL_ANSWER_RULES)

    def test_runtime_context_injects_current_date_and_web_toggle(self) -> None:
        messages = [
            {"role": "system", "content": "system"},
            {"role": "user", "content": "今天的日期是？"},
        ]
        out = ChatPage._inject_runtime_context(
            SimpleNamespace(_request_web_search=True), messages
        )
        content = out[-1]["content"]
        self.assertIn("当前本地日期时间", content)
        self.assertIn(dt.datetime.now().strftime("%Y-%m-%d"), content)
        self.assertIn("联网搜索开关", content)
        self.assertIn("已开启", content)

        messages2 = [{"role": "user", "content": "你现在能联网吗"}]
        out2 = ChatPage._inject_runtime_context(
            SimpleNamespace(_request_web_search=False), messages2
        )
        self.assertIn("未开启", out2[-1]["content"])

    def test_live_token_append_uses_hidden_marker(self) -> None:
        from PySide6.QtGui import QTextDocument

        class FakeDisplay:
            def __init__(self) -> None:
                self._doc = QTextDocument()
                self._doc.setHtml("<p>hello" + ChatPage._STREAM_MARKER + "</p>")

            def document(self) -> QTextDocument:
                return self._doc

        fake = SimpleNamespace(
            chat_display=FakeDisplay(), _STREAM_MARKER=ChatPage._STREAM_MARKER
        )
        self.assertTrue(ChatPage._append_live_token(fake, " world\n第二行"))
        text = fake.chat_display.document().toPlainText()
        self.assertIn("hello world", text)
        self.assertIn("第二行", text)
        self.assertIn(ChatPage._STREAM_MARKER, text)

    def test_legacy_general_prompt_is_migrated(self) -> None:
        raw = {
            "sessions": [
                {
                    "session_id": "s1",
                    "title": "旧会话",
                    "system_prompt": LEGACY_GENERAL_PROMPT,
                    "params": {},
                    "messages": [],
                }
            ]
        }
        loaded = ChatPage._parse_sessions_payload(None, raw)
        self.assertEqual(
            loaded["s1"].system_prompt, BUILTIN_PROMPT_TEMPLATES["通用助手"]
        )

    def test_crash_logging_writes_file_and_keeps_hooks(self) -> None:
        old_sys_hook = sys.excepthook
        old_thread_hook = threading.excepthook
        try:
            with tempfile.TemporaryDirectory() as td, mock.patch("run.sys.stderr", io.StringIO()):
                log_path = run_module.install_crash_logging(show_dialog=False, log_dir=Path(td))
                try:
                    raise RuntimeError("crash-probe")
                except RuntimeError:
                    sys.excepthook(*sys.exc_info())
                text = log_path.read_text(encoding="utf-8")
                self.assertIn("crash-probe", text)
                self.assertIn("uncaught exception", text)
        finally:
            sys.excepthook = old_sys_hook
            threading.excepthook = old_thread_hook


if __name__ == "__main__":
    unittest.main()
