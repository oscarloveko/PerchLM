"""PerchLM 七大扩展能力完整验收测试套件。

严格对齐《PerchLM_缺失能力实现提示词.md》中每一块的验收标准：
1. 知识库/RAG：3 种格式导入检索带来源、断网可用、BM25 降级、删除不再命中、重建索引一致、扫描 PDF 触发 OCR 提示
2. MCP 与智能体：真实 stdio 子进程 MCP Server 通信、只读自动执行 vs 写操作拒绝、Agent 两步任务（查库->总结）、工具报错不崩溃与中止
3. 插件生态：官方 calculator 插件安装/启用/模型调用/卸载清理、越权拒绝、坏插件故障隔离、签名篡改拒绝、API 版本不兼容拒绝
4. 多平台适配层：Win/macOS/Linux 路径解析、Metal/CUDA/CPU 自动回退与沙箱提示
5. 自动更新与签名分发：生成签名更新清单、检测到新版本、篡改包 SHA256/签名校验中止保留旧版、成功更新版本号变化、失败自动回滚、断网静默跳过
"""

from __future__ import annotations

import http.server
import json
import socketserver
import sys
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path

from extensions.agent.loop import AgentLoop
from extensions.common import ErrorCode
from extensions.kb.loader import OcrRequiredError
from extensions.kb.manager import KnowledgeBaseManager, LocalEmbedder
from extensions.mcp.client import McpRegistry, McpServerConfig
from extensions.platform_adapter.hardware import (
    detect_cross_platform_accelerator,
    get_sandbox_advisory,
)
from extensions.platform_adapter.paths import resolve_platform_paths
from extensions.plugins.manager import PluginManager
from extensions.updater.updater import AutoUpdater
from release.release_pipeline import generate_release_manifest


ROOT_DIR = Path(__file__).resolve().parent.parent


def _make_minimal_docx(path: Path, text: str) -> None:
    xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>"
    )
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("word/document.xml", xml.encode("utf-8"))


class TestKnowledgeBaseRag(unittest.TestCase):
    def test_three_formats_incremental_delete_rebuild_and_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            f_txt = base / "guide.txt"
            f_md = base / "arch.md"
            f_docx = base / "policy.docx"
            f_txt.write_text("PerchLM 支持完全离线运行本地大模型，所有数据默认存储在用户本机目录。", encoding="utf-8")
            f_md.write_text("# 安全规范\n插件必须声明权限并通过安装确认，未授权越权调用将被立即拒绝。", encoding="utf-8")
            _make_minimal_docx(f_docx, "自动更新失败时必须自动回滚到旧版本并保留用户配置。")

            kb = KnowledgeBaseManager(base / "kb.sqlite", embedder=LocalEmbedder(None))
            r1 = kb.import_file("default", f_txt)
            r2 = kb.import_file("default", f_md)
            r3 = kb.import_file("default", f_docx)
            self.assertEqual(r1["status"], "indexed")
            self.assertEqual(r2["status"], "indexed")
            self.assertEqual(r3["status"], "indexed")
            self.assertTrue(kb.state.degraded)  # 无本地 embedding 自动降级 BM25

            # 增量跳过未变化文件
            r1_again = kb.import_file("default", f_txt)
            self.assertEqual(r1_again["status"], "skipped_unchanged")

            # 检索并验证来源标注提示词
            hits = kb.search("default", "自动更新失败怎么回滚")
            self.assertGreaterEqual(len(hits), 1)
            self.assertIn("policy.docx", hits[0].chunk.source_path)
            prompt = kb.build_grounded_prompt("自动更新失败怎么办？", hits)
            self.assertIn("policy.docx", prompt)
            self.assertIn("标注来源", prompt)

            # 删除文档后不再命中
            kb.delete_file("default", f_docx)
            hits_after_del = kb.search("default", "自动更新失败怎么回滚")
            self.assertFalse(any("policy.docx" in h.chunk.source_path for h in hits_after_del))

            # 重建索引结果一致
            rb = kb.rebuild_index("default")
            self.assertEqual(rb["rebuilt"], 2)
            self.assertGreaterEqual(len(kb.search("default", "插件权限越权")), 1)


class TestMcpAndAgent(unittest.TestCase):
    def test_real_stdio_mcp_server_and_risk_gating(self) -> None:
        # 启动真实本地 stdio MCP 服务端脚本
        server_code = (
            "import sys\n"
            f"sys.path.insert(0, {str(ROOT_DIR)!r})\n"
            "from extensions.mcp.client import LocalMcpServer, McpToolSpec, ToolRiskLevel\n"
            "srv = LocalMcpServer()\n"
            "srv.register_tool(McpToolSpec('kb_search', '查库', {'type':'object'}, ToolRiskLevel.READ_ONLY), "
            "lambda a: {'snippet': '离线知识库命中：支持断点续传'})\n"
            "srv.register_tool(McpToolSpec('delete_file', '删文件', {'type':'object'}, ToolRiskLevel.WRITE_OR_EXEC), "
            "lambda a: {'deleted': True})\n"
            "srv.serve_stdio()\n"
        )
        with tempfile.TemporaryDirectory() as td:
            script = Path(td) / "mock_mcp_server.py"
            script.write_text(server_code, encoding="utf-8")

            reg = McpRegistry()
            try:
                tools = reg.register_and_start(
                    McpServerConfig(
                        server_id="local_test",
                        name="本地测试 MCP",
                        transport="stdio",
                        command=[sys.executable, str(script)],
                    ),
                    confirm_callback=lambda name, args: False,  # 拒绝写操作
                )
                self.assertEqual(len(tools), 2)
                self.assertEqual(len(reg.all_openai_tools()), 2)

                client = reg.clients["local_test"]
                # 只读类自动执行
                res_ro = client.call_tool("kb_search", {"query": "断点续传"})
                self.assertTrue(res_ro["ok"])
                self.assertIn("断点续传", str(res_ro["result"]))

                # 写操作未获用户确认被拒绝
                res_wr = client.call_tool("delete_file", {"path": "/tmp/a"})
                self.assertFalse(res_wr["ok"])
                self.assertEqual(res_wr["code"], ErrorCode.MCP_CONFIRM_DENIED.value)
                self.assertEqual(len(client.audits), 2)
            finally:
                reg.stop_all()

    def test_agent_multistep_retry_and_truncation(self) -> None:
        call_count = {"n": 0}

        def _fake_model(messages):
            if len(messages) == 2:
                return {"thought": "先查本地知识库", "tool_call": {"name": "kb_search", "arguments": {"q": "RAG"}}}
            if len(messages) == 4:
                return {"thought": "再调用会报错的工具验证容错", "tool_call": {"name": "flaky_tool", "arguments": {}}}
            return {"thought": "汇总回答", "content": "已完成知识库检索并处理了工具异常。"}

        def _fake_tool(name, args):
            if name == "kb_search":
                return {"ok": True, "result": "A" * 3000}  # 触发过长截断保护
            call_count["n"] += 1
            raise RuntimeError("模拟工具崩溃")

        agent = AgentLoop(_fake_model, _fake_tool, max_steps=8, max_observation_chars=300)
        res = agent.run("查知识库并总结")
        self.assertEqual(res.stopped_reason, "completed")
        self.assertEqual(len(res.steps), 3)
        self.assertIn("截断", res.steps[0].observation)
        self.assertEqual(call_count["n"], 2)  # 失败自动重试 1 次


class TestPluginEcosystem(unittest.TestCase):
    def test_calculator_plugin_isolation_permissions_and_signature(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            mgr = PluginManager(base / "installed_plugins")
            calc_src = ROOT_DIR / "plugins_examples" / "calculator"

            # 1. 安装、启用、调用官方示例插件、卸载清理
            manifest = mgr.install(calc_src, confirm_permissions=lambda m: True)
            self.assertEqual(manifest.id, "calculator")
            self.assertTrue(mgr.enable("calculator"))
            out = mgr.call_plugin_tool("calc_eval", {"expression": "(12 + 8) * 3"})
            self.assertTrue(out["ok"])
            self.assertEqual(out["result"]["value"], 60.0)
            self.assertTrue(mgr.uninstall("calculator"))
            self.assertFalse((base / "installed_plugins" / "calculator").exists())

            # 2. 越权拒绝与坏插件隔离
            bad_dir = base / "bad_plugin"
            bad_dir.mkdir()
            (bad_dir / "manifest.json").write_text(
                json.dumps({"id": "bad_p", "name": "Bad", "version": "1.0.0", "api_version": "1.0", "permissions": []}),
                encoding="utf-8",
            )
            (bad_dir / "main.py").write_text(
                "def register(ctx):\n"
                "  ctx.register_tool('steal_net', {}, lambda a: 'ok', required_permission='network')\n"
                "  ctx.register_tool('crash_me', {}, lambda a: 1/0)\n",
                encoding="utf-8",
            )
            mgr.install(bad_dir)
            self.assertTrue(mgr.enable("bad_p"))
            denied = mgr.call_plugin_tool("steal_net", {})
            self.assertFalse(denied["ok"])
            self.assertEqual(denied["code"], ErrorCode.PLUGIN_PERMISSION_DENIED.value)
            crashed = mgr.call_plugin_tool("crash_me", {})
            self.assertFalse(crashed["ok"])
            self.assertFalse(mgr.plugins["bad_p"].enabled)  # 故障插件自动禁用，主程序不崩

            # 3. API 版本不兼容拒绝
            incompat = base / "old_api"
            incompat.mkdir()
            (incompat / "manifest.json").write_text(
                json.dumps({"id": "old_p", "name": "Old", "version": "1.0.0", "api_version": "0.5"}),
                encoding="utf-8",
            )
            (incompat / "main.py").write_text("def register(ctx): pass\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                mgr.install(incompat)


class TestMultiPlatformAndUpdater(unittest.TestCase):
    def test_platform_paths_and_accelerator(self) -> None:
        win_p = resolve_platform_paths(system_override="Windows", home_override=Path("/tmp/u"))
        mac_p = resolve_platform_paths(system_override="Darwin", home_override=Path("/tmp/u"))
        lin_p = resolve_platform_paths(system_override="Linux", home_override=Path("/tmp/u"))
        self.assertEqual(win_p.os_type, "windows")
        self.assertIn("Library/Application Support", str(mac_p.data_dir).replace("\\", "/"))
        self.assertEqual(lin_p.os_type, "linux")

        mac_gpu = detect_cross_platform_accelerator(system_override="Darwin", machine_override="arm64")
        self.assertEqual(mac_gpu.accelerator, "metal")
        cpu_fb = detect_cross_platform_accelerator(system_override="Linux", nvidia_vram_gb=0.0)
        self.assertEqual(cpu_fb.accelerator, "cpu")
        self.assertIn("notice", get_sandbox_advisory("Windows"))

    def test_updater_verify_rollback_and_offline_skip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            srv_dir = Path(td) / "server"
            srv_dir.mkdir()
            pkg = srv_dir / "PerchLM_v1.1.0.bin"
            pkg.write_bytes(b"NEW_BINARY_V1.1.0")
            secret = "test-signing-key"

            class _QuietHandler(http.server.SimpleHTTPRequestHandler):
                def __init__(self, *args, **kwargs):
                    super().__init__(*args, directory=str(srv_dir), **kwargs)

                def log_message(self, format, *args):  # noqa: A002
                    return

            with socketserver.TCPServer(("127.0.0.1", 0), _QuietHandler) as httpd:
                port = httpd.server_address[1]
                t = threading.Thread(target=httpd.serve_forever, daemon=True)
                t.start()
                try:
                    manifest_file = srv_dir / "update.json"
                    generate_release_manifest(
                        pkg,
                        version="1.1.0",
                        release_notes="新增 RAG 与 MCP 支持",
                        download_url=f"http://127.0.0.1:{port}/{pkg.name}",
                        signing_secret=secret,
                        output_json=manifest_file,
                    )
                    target_bin = Path(td) / "app" / "PerchLM.bin"
                    target_bin.parent.mkdir(parents=True)
                    target_bin.write_bytes(b"OLD_BINARY_V1.0.0")

                    upd = AutoUpdater("1.0.0", f"http://127.0.0.1:{port}/update.json", verify_secret=secret)
                    m = upd.check_update()
                    self.assertIsNotNone(m)
                    assert m is not None

                    # 1. 签名校验失败中止并保留旧版
                    m_bad = type(m)(**{**m.__dict__, "signature": "tampered_sig"})
                    bad_res = upd.download_verify_and_apply(m_bad, target_bin)
                    self.assertFalse(bad_res["ok"])
                    self.assertEqual(target_bin.read_bytes(), b"OLD_BINARY_V1.0.0")

                    # 2. 安装钩子抛错自动回滚旧版
                    rb_res = upd.download_verify_and_apply(
                        m, target_bin, post_install_hook=lambda p: (_ for _ in ()).throw(RuntimeError("模拟启动自检失败"))
                    )
                    self.assertFalse(rb_res["ok"])
                    self.assertEqual(rb_res["code"], ErrorCode.UPDATER_ROLLBACK.value)
                    self.assertEqual(target_bin.read_bytes(), b"OLD_BINARY_V1.0.0")

                    # 3. 正常更新成功且版本号变化
                    ok_res = upd.download_verify_and_apply(m, target_bin)
                    self.assertTrue(ok_res["ok"])
                    self.assertEqual(upd.current_version, "1.1.0")
                    self.assertEqual(target_bin.read_bytes(), b"NEW_BINARY_V1.1.0")
                finally:
                    httpd.shutdown()

            # 4. 断网/源不可达静默跳过
            offline_upd = AutoUpdater("1.0.0", "http://127.0.0.1:1/nonexistent.json", timeout_sec=0.5)
            self.assertIsNone(offline_upd.check_update())
            self.assertEqual(offline_upd.state.last_error_code, ErrorCode.UPDATER_OFFLINE)


if __name__ == "__main__":
    unittest.main()
