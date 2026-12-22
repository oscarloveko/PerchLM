"""扩展模块合并到主程序后的回归测试（Windows 下也必须可重复运行）。"""

from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from extensions.agent.loop import AgentLoop
from extensions.common import ErrorCode
from extensions.kb.loader import OcrRequiredError
from extensions.mcp.client import (
    McpClient,
    McpServerConfig,
    McpToolSpec,
    ToolRiskLevel,
    _infer_tool_risk_level,
)
from extensions.plugins.manager import PluginManager
from extensions.updater.updater import AutoUpdater, UpdateManifest
from perchlm.core.extension_center import ExtensionCenter
from perchlm.core.tool_agent import (
    LocalAgentModel,
    build_agent_tools,
    execute_agent_tool,
)
from perchlm.ui.pages.chat_page import ChatPage

PROJECT_ROOT = Path(__file__).resolve().parents[1]
CALC_PLUGIN = PROJECT_ROOT / "plugins_examples" / "calculator"


def _make_text_pdf(path: Path, text: str) -> None:
    content = f"BT /F1 12 Tf 20 100 Td ({text}) Tj ET".encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 400 144] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(content)).encode() + b" >>\nstream\n" + content + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    output = b"%PDF-1.4\n"
    offsets = []
    for index, obj in enumerate(objects, 1):
        offsets.append(len(output))
        output += f"{index} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(output)
    output += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        output += f"{offset:010d} 00000 n \n".encode()
    output += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    path.write_bytes(output)


class TestKnowledgeBaseIntegration(unittest.TestCase):
    def test_import_search_context_and_chat_injection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            center = ExtensionCenter(app_home=home, restore_plugins=False)
            docs = home / "docs_src"
            docs.mkdir()
            doc = docs / "epq_notes.md"
            doc.write_text("# 研究问题\n\n本地知识库测试，关于 EPQ 研究问题与本地检索。\n", encoding="utf-8")

            first = center.import_kb_file(doc)
            self.assertEqual(first["status"], "indexed")
            second = center.import_kb_file(doc)
            self.assertEqual(second["status"], "skipped_unchanged")

            hits = center.kb_search("研究问题", top_k=3)
            self.assertTrue(hits)
            context = center.build_kb_context(hits, start_index=4)
            self.assertIn("[4]", context)
            self.assertIn("epq_notes.md", context)

            fake = SimpleNamespace(
                _request_kb=True,
                extension_center=center,
                _pending_query="研究问题",
                _pending_kb_hits=[],
            )
            kb_hits = ChatPage._maybe_get_kb_hits(fake, "qa")
            self.assertTrue(kb_hits)
            self.assertEqual(len(fake._pending_kb_hits), len(kb_hits))
            self.assertEqual(ChatPage._maybe_get_kb_hits(fake, "casual_chat"), [])

            sources = ChatPage._kb_pseudo_sources(kb_hits)
            self.assertTrue(sources and sources[0].title.startswith("本地知识库："))

    def test_blank_pdf_reports_ocr_required(self) -> None:
        try:
            from pypdf import PdfWriter
        except ImportError:
            self.skipTest("pypdf not installed")
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            center = ExtensionCenter(app_home=home, restore_plugins=False)
            pdf = home / "scan.pdf"
            writer = PdfWriter()
            writer.add_blank_page(width=120, height=120)
            with pdf.open("wb") as fh:
                writer.write(fh)
            with self.assertRaises(OcrRequiredError):
                center.import_kb_file(pdf)

    def test_pdf_text_and_html_import(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            center = ExtensionCenter(app_home=home, restore_plugins=False)
            pdf = home / "text.pdf"
            _make_text_pdf(pdf, "RAG PDF text test")
            html_file = home / "page.html"
            html_file.write_text(
                "<html><body><h1>网页标题</h1><p>HTML 本地知识库导入测试，关于离线检索。</p></body></html>",
                encoding="utf-8",
            )
            pdf_result = center.import_kb_file(pdf)
            html_result = center.import_kb_file(html_file)
            self.assertEqual(pdf_result["status"], "indexed")
            self.assertEqual(html_result["status"], "indexed")
            self.assertTrue(center.kb_search("RAG PDF", top_k=3))
            self.assertTrue(center.kb_search("离线检索", top_k=3))


class TestPluginHardening(unittest.TestCase):
    def test_rejects_traversal_id_and_zip_slip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            manager = PluginManager(home / "plugins")
            bad = home / "bad_plugin"
            bad.mkdir()
            (bad / "main.py").write_text("def register(ctx):\n    pass\n", encoding="utf-8")
            (bad / "manifest.json").write_text(
                json.dumps(
                    {
                        "id": "../../escape",
                        "name": "bad",
                        "version": "1.0.0",
                        "api_version": "1.0",
                        "entry": "main.py",
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                manager.install(bad)

            evil_zip = home / "evil.zip"
            with zipfile.ZipFile(evil_zip, "w") as zf:
                zf.writestr("../outside.txt", "x")
                zf.writestr("manifest.json", "{}")
            with self.assertRaises(ValueError):
                manager.install(evil_zip)

    def test_plugin_state_persistence_and_signature_check(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            plugins_dir = home / "plugins"
            src = home / "calc"
            shutil.copytree(CALC_PLUGIN, src)

            manager = PluginManager(plugins_dir)
            manifest = manager.install(src, confirm_permissions=lambda _m: True)
            self.assertEqual(manifest.id, "calculator")
            self.assertTrue(manager.enable("calculator"))

            manager2 = PluginManager(plugins_dir)
            self.assertIn("calculator", manager2.plugins)
            self.assertFalse(manager2.plugins["calculator"].enabled)
            manager2.restore_enabled_plugins()
            self.assertTrue(manager2.plugins["calculator"].enabled)
            manager2.disable("calculator")

            manager3 = PluginManager(plugins_dir)
            manager3.restore_enabled_plugins()
            self.assertFalse(manager3.plugins["calculator"].enabled)

            bad = home / "bad_sig"
            shutil.copytree(CALC_PLUGIN, bad)
            manifest_path = bad / "manifest.json"
            raw = json.loads(manifest_path.read_text(encoding="utf-8"))
            raw["signature_sha256"] = "0" * 64
            manifest_path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
            with self.assertRaises(ValueError):
                manager3.install(bad)

    def test_calculator_limits_and_does_not_crash_plugin(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            src = home / "calc"
            shutil.copytree(CALC_PLUGIN, src)
            manager = PluginManager(home / "plugins")
            manager.install(src, confirm_permissions=lambda _m: True)
            self.assertTrue(manager.enable("calculator"))

            good = manager.call_plugin_tool("calc_eval", {"expression": "(12 + 8) * 3"})
            self.assertTrue(good["ok"])
            self.assertEqual(good["result"]["value"], 60.0)

            too_big = manager.call_plugin_tool("calc_eval", {"expression": "9**9**9"})
            self.assertTrue(too_big["ok"])
            self.assertIn("error", too_big["result"])
            self.assertTrue(manager.plugins["calculator"].enabled)

            zero = manager.call_plugin_tool("calc_eval", {"expression": "1/0"})
            self.assertTrue(zero["ok"])
            self.assertIn("error", zero["result"])
            self.assertTrue(manager.plugins["calculator"].enabled)


class TestMcpAndAgentHardening(unittest.TestCase):
    def test_risk_level_defaults_to_high_for_unknown_tools(self) -> None:
        self.assertEqual(_infer_tool_risk_level({"name": "x"}), ToolRiskLevel.WRITE_OR_EXEC)
        self.assertEqual(
            _infer_tool_risk_level({"annotations": {"readOnlyHint": True}}),
            ToolRiskLevel.READ_ONLY,
        )
        self.assertEqual(
            _infer_tool_risk_level(
                {"annotations": {"readOnlyHint": True, "destructiveHint": True}}
            ),
            ToolRiskLevel.WRITE_OR_EXEC,
        )
        self.assertEqual(
            _infer_tool_risk_level({"risk_level": "read_only"}),
            ToolRiskLevel.READ_ONLY,
        )

    def test_high_risk_tool_denied_without_confirmation(self) -> None:
        client = McpClient(
            McpServerConfig(server_id="s", name="s", transport="http", url="http://127.0.0.1:1/")
        )
        client.tools["danger"] = McpToolSpec(
            name="danger",
            description="danger",
            input_schema={"type": "object", "properties": {}},
            risk_level=ToolRiskLevel.WRITE_OR_EXEC,
        )
        result = client.call_tool("danger", {})
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], ErrorCode.MCP_CONFIRM_DENIED.value)

    def test_agent_only_exposes_read_only_mcp_tools(self) -> None:
        class _FakeClient:
            def __init__(self) -> None:
                self.tools = {
                    "read": McpToolSpec("read", "read", {"type": "object"}, ToolRiskLevel.READ_ONLY),
                    "write": McpToolSpec("write", "write", {"type": "object"}, ToolRiskLevel.WRITE_OR_EXEC),
                }

            def call_tool(self, name, args):
                return {"ok": True, "result": f"called:{name}"}

        center = SimpleNamespace(
            kb=object(),
            plugins=SimpleNamespace(plugins={}),
            mcp=SimpleNamespace(clients={"srv": _FakeClient()}),
        )
        tools = build_agent_tools(center)  # type: ignore[arg-type]
        names = {t.name for t in tools}
        self.assertIn("mcp__srv__read", names)
        self.assertNotIn("mcp__srv__write", names)
        # 模型偶尔省略命名空间时，只做唯一后缀兼容
        result = execute_agent_tool(tools, "read", {})
        self.assertTrue(result["ok"])
        self.assertEqual(result["result"], "called:read")

    def test_agent_model_failure_is_returned_not_raised(self) -> None:
        def _boom(_messages):
            raise RuntimeError("model down")

        loop = AgentLoop(_boom, lambda _name, _args: {"ok": True, "result": "x"})
        result = loop.run("hello")
        self.assertEqual(result.stopped_reason, "error")
        self.assertIn("model down", result.final_answer)

    def test_repeated_identical_tool_call_stops_with_real_result(self) -> None:
        def _stuck_model(_messages):
            return {
                "thought": "再查一次",
                "tool_call": {"name": "kb_search", "arguments": {"query": "x"}},
            }

        calls = {"n": 0}

        def _executor(_name, _args):
            calls["n"] += 1
            return {"ok": True, "result": "真实结果"}

        loop = AgentLoop(_stuck_model, _executor, max_steps=8)
        result = loop.run("查一下")
        self.assertEqual(calls["n"], 1)
        self.assertEqual(result.stopped_reason, "repeated_tool_call")
        self.assertIn("真实结果", result.final_answer)

    def test_local_agent_model_parses_protocol_and_falls_back(self) -> None:
        class _FakeResp:
            def __init__(self, content: str) -> None:
                self.payload = json.dumps(
                    {"choices": [{"message": {"content": content}}]}, ensure_ascii=False
                ).encode("utf-8")

            def read(self) -> bytes:
                return self.payload

            def __enter__(self):
                return self

            def __exit__(self, *_exc):
                return False

        model = LocalAgentModel("http://127.0.0.1:11435/v1", "key", [])
        tool_json = json.dumps(
            {
                "thought": "需要计算",
                "tool_call": {"name": "plugin__calculator__calc_eval", "arguments": {"expression": "1+1"}},
            },
            ensure_ascii=False,
        )
        with mock.patch(
            "perchlm.core.tool_agent.urlopen", return_value=_FakeResp(tool_json)
        ):
            parsed = model([{"role": "user", "content": "算一下 1+1"}])
        self.assertEqual(parsed["tool_call"]["name"], "plugin__calculator__calc_eval")

        with mock.patch(
            "perchlm.core.tool_agent.urlopen", return_value=_FakeResp("这不是 JSON")
        ):
            fallback = model([{"role": "user", "content": "你好"}])
        self.assertEqual(fallback["content"], "这不是 JSON")


class TestUpdaterStreamingRollback(unittest.TestCase):
    class _FakeResponse:
        def __init__(self, data: bytes) -> None:
            self.data = data
            self.pos = 0

        def read(self, size: int = -1) -> bytes:
            if size < 0:
                chunk = self.data[self.pos :]
                self.pos = len(self.data)
                return chunk
            chunk = self.data[self.pos : self.pos + size]
            self.pos += len(chunk)
            return chunk

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

    def test_first_install_failure_removes_partial_target(self) -> None:
        payload = b"new executable bytes"
        sha = hashlib.sha256(payload).hexdigest()
        manifest = UpdateManifest(
            version="2.0.0",
            release_notes="",
            download_url="https://example.invalid/PerchLM.exe",
            sha256=sha,
            signature="",
        )
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "PerchLM.exe"

            def _hook(_path: Path) -> None:
                raise RuntimeError("post install check failed")

            with mock.patch(
                "extensions.updater.updater.urlopen",
                return_value=self._FakeResponse(payload),
            ):
                updater = AutoUpdater("1.0.0", "https://example.invalid/update.json")
                result = updater.download_verify_and_apply(
                    manifest, target, post_install_hook=_hook
                )
            self.assertFalse(result["ok"])
            self.assertEqual(result["code"], ErrorCode.UPDATER_ROLLBACK.value)
            self.assertFalse(target.exists())

    def test_sha_mismatch_keeps_old_target(self) -> None:
        payload = b"new executable bytes"
        manifest = UpdateManifest(
            version="2.0.0",
            release_notes="",
            download_url="https://example.invalid/PerchLM.exe",
            sha256="0" * 64,
            signature="",
        )
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "PerchLM.exe"
            target.write_bytes(b"old version")
            with mock.patch(
                "extensions.updater.updater.urlopen",
                return_value=self._FakeResponse(payload),
            ):
                updater = AutoUpdater("1.0.0", "https://example.invalid/update.json")
                result = updater.download_verify_and_apply(manifest, target)
            self.assertFalse(result["ok"])
            self.assertEqual(target.read_bytes(), b"old version")


if __name__ == "__main__":
    unittest.main()
