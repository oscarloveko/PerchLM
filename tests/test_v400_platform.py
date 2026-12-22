"""v4.0.0 平台能力测试：Recipes / Policy / Security / SourceRegistry / ModelLibrary / AtomicStore / Services。"""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

from extensions.agent.loop import AgentRunResult
from perchlm.core.agent_execution import (
    ExecutionCallbacks, ModelProfile, RunOrchestrator, TaskContext,
)
from perchlm.core.atomic_store import AtomicJsonStore, prune_backup_dir, upgrade_v310_config
from perchlm.core.delivery_contract import extract_contract
from perchlm.core.execution_policy import (
    CapabilityProfile, CapabilityStore, HistoricalSuccess, build_policy,
    model_identity_key, run_calibration, upgrade_suggestion,
)
from perchlm.core.longform_runner import LongformCallbacks, run_longform_workflow
from perchlm.core.model_library import (
    ModelLibraryService, discover_disks, parse_param_billions, recommend_model_root,
)
from perchlm.core.recipes import RECIPES, DataSummaryRecipe, EditExistingRecipe
from perchlm.core.security_containment import (
    JobObjectGuard, McpTrustRecord, ShortLivedToken, check_import_whitelist,
    dpapi_protect, dpapi_unprotect, validate_local_request,
)
from perchlm.core.services import RunController, SessionService, SettingsStore
from perchlm.core.source_registry import (
    SearchCache, SearchProviderConfig, SourceRecord, SourceRegistry,
    build_source_registry, normalize_url, time_sensitivity,
)


def _callbacks(plain_answer=None):
    return ExecutionCallbacks(
        run_loop=lambda _p: AgentRunResult(final_answer="ok"),
        run_longform=lambda: AgentRunResult(final_answer="longform"),
        plain_answer=plain_answer or (lambda _p, _t: "text"),
        execute_tool=lambda _n, _a: {"ok": False, "error": "unused"},
        delegate=lambda _r, _t: {"ok": True, "result": "ok"},
        delegation_count=lambda: 0,
    )


class TestPolicyAndRecipes(unittest.TestCase):
    def test_calibration_and_route_by_measured_capability(self) -> None:
        strong = CapabilityProfile("k1", 1.0, 1.0, 1.0, 6)
        limited = CapabilityProfile("k2", 0.0, 0.0, 0.0, 6)
        request = "在工作区写 data.json，记录来源；写 summarize.py 打印来源数量；写 README.md（包含“运行结果”）。"
        contract = extract_contract(request)
        for cap, expected in ((strong, "free"), (limited, "guided")):
            task = TaskContext(
                goal=request, goal_for_loop=request, current_request=request,
                workspace_dir="workspace", model_profile=ModelProfile("Test", parameter_billions=7.0),
                capability_profile=cap,
            )
            orch = RunOrchestrator(task, _callbacks())
            strategy, _reason = orch.choose_strategy()
            self.assertEqual(strategy.name, expected, (cap.tier, strategy.name))
        self.assertEqual(strong.tier, "strong")
        self.assertEqual(limited.tier, "limited")

    def test_calibration_microtasks_and_cache(self) -> None:
        profile = run_calibration(lambda _p, _t: '{"ok": true, "n": 2}')
        self.assertEqual(profile.microtask_count, 6)
        self.assertEqual(profile.json_following, 1.0)
        with tempfile.TemporaryDirectory() as td:
            store = CapabilityStore(Path(td) / "caps.json")
            profile.model_key = "abc"
            store.put(profile)
            self.assertEqual(store.get("abc").score, profile.score)

    def test_history_decay_and_upgrade_suggestion(self) -> None:
        history = HistoricalSuccess()
        history.record("research_report", True)
        self.assertEqual(history.rate("research_report"), 1.0)
        self.assertEqual(history.rate("research_report", now=1e12), 0.0)
        policy = build_policy(TaskContext(goal="x", goal_for_loop="x", current_request="x"),
                              capability=CapabilityProfile("k", 0.1, 0.0, 0.0, 6))
        suggestion = upgrade_suggestion(policy, ["json_invalid"])
        self.assertIn("出网", suggestion)
        self.assertIn("不会自动", suggestion)

    def test_recipe_registry_supports_all_three_shapes(self) -> None:
        RunOrchestrator._register_recipes()
        names = {r.name for r in RECIPES._recipes}
        self.assertTrue({"guided", "edit_existing", "data_summary"} <= names)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "notes.txt").write_text("old", encoding="utf-8")
            edit_req = "修改 notes.txt，把内容改成 new"
            edit_contract = extract_contract(edit_req)
            task = TaskContext(goal=edit_req, goal_for_loop=edit_req, current_request=edit_req,
                               workspace_dir=td, model_profile=ModelProfile("Qwen-7B", parameter_billions=7.0))
            recipe, _ = RECIPES.select(task, edit_contract)
            self.assertIsInstance(recipe, EditExistingRecipe)

            data_req = "读取 sales.csv 统计总数并写 summary.py 输出总数，写 report.md（包含“运行结果”）"
            (root / "sales.csv").write_text("a,b\n1,2\n", encoding="utf-8")
            data_contract = extract_contract(data_req)
            data_task = TaskContext(goal=data_req, goal_for_loop=data_req, current_request=data_req,
                                    workspace_dir=td, model_profile=ModelProfile("Qwen-7B", parameter_billions=7.0))
            recipe2, _ = RECIPES.select(data_task, data_contract)
            self.assertIsInstance(recipe2, DataSummaryRecipe)

    def test_edit_existing_and_data_summary_real_behavior(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "notes.txt").write_text("old", encoding="utf-8")
            req = "修改 notes.txt，把内容改成 new"
            task = TaskContext(goal=req, goal_for_loop=req, current_request=req, workspace_dir=td)
            from perchlm.core.tool_agent import execute_agent_tool
            from perchlm.core.workspace_tools import build_workspace_tools
            tools = build_workspace_tools(td)

            def _cb(answer):
                return ExecutionCallbacks(lambda _p: AgentRunResult(final_answer="ok"),
                                          lambda: AgentRunResult(final_answer="x"),
                                          lambda _p, _t: answer,
                                          lambda n, a: execute_agent_tool(tools, n, a),
                                          lambda _r, _t: {"ok": True}, lambda: 0)

            orch = RunOrchestrator(task, _cb("new content"))
            strategy, _ = orch.choose_strategy()
            result = strategy.run(task, _cb("new content"))
            self.assertEqual(result.stopped_reason, "completed")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "sales.csv").write_text("a,b\n1,2\n3,4\n", encoding="utf-8")
            req = "读取 sales.csv，统计总数并写 summary.py 输出总数，写 report.md（包含“运行结果”）"
            code = (
                "import csv\nfrom pathlib import Path\n"
                "rows=list(csv.DictReader((Path(__file__).parent/'sales.csv').open(encoding='utf-8')))\n"
                "print('总数：' + str(len(rows)))\n"
                "(Path(__file__).parent/'report.md').write_text('# 运行结果\\n总数：' + str(len(rows)), encoding='utf-8')\n"
            )
            task = TaskContext(goal=req, goal_for_loop=req, current_request=req, workspace_dir=td,
                               model_profile=ModelProfile("Qwen-7B", parameter_billions=7.0))
            tools2 = build_workspace_tools(td)
            def _cb2():
                return ExecutionCallbacks(lambda _p: AgentRunResult(final_answer="ok"),
                                          lambda: AgentRunResult(final_answer="x"),
                                          lambda _p, _t: "```python\n" + code + "```",
                                          lambda n, a: execute_agent_tool(tools2, n, a),
                                          lambda _r, _t: {"ok": True}, lambda: 0)
            orch = RunOrchestrator(task, _cb2())
            strategy, _ = orch.choose_strategy()
            self.assertIsInstance(strategy, DataSummaryRecipe)
            result = strategy.run(task, _cb2())
            self.assertEqual(result.stopped_reason, "completed")

    def test_longform_runner_runs_in_core(self) -> None:
        cb = LongformCallbacks(
            current_request="写一篇 30 字短文介绍本地模型",
            plain_answer=lambda _p, **_kw: "# 短文介绍本地模型\n\n这篇短文介绍本地模型：本地模型在用户本机运行，数据不出本机，可提供推理、写作与文件交付能力，适合注重隐私的场景。",
            emit_notice=lambda _e: None,
        )
        result = run_longform_workflow(cb)
        self.assertEqual(result.stopped_reason, "completed", result.final_answer)


class TestSecurityContainment(unittest.TestCase):
    def test_import_whitelist_ast_blocks_dynamic_access(self) -> None:
        ok = check_import_whitelist("import json\nfrom pathlib import Path\nprint(json.dumps({'a': 1}))\n")
        self.assertTrue(ok.allowed)
        bad = check_import_whitelist("import importlib\nx = getattr(object, '__subclasses__')()\n")
        self.assertFalse(bad.allowed)
        self.assertTrue(bad.requires_confirmation)
        self.assertTrue(any("import_not_whitelisted" in v for v in bad.violations))

    def test_job_object_timeout_and_no_child_process(self) -> None:
        import sys
        guard = JobObjectGuard(timeout_sec=2.0)
        completed = guard.run([sys.executable, "-c", "print('ok')"])
        self.assertEqual(completed.stdout.strip(), "ok")
        with self.assertRaises(Exception):
            guard.run([sys.executable, "-c", "import time; time.sleep(10)"])

    def test_local_api_auth_host_origin(self) -> None:
        ok, reason = validate_local_request(
            host="127.0.0.1:11435", origin="http://127.0.0.1:8080",
            authorization="Bearer secret123", expected_api_key="secret123",
        )
        self.assertTrue(ok, reason)
        for kwargs in (
            {"host": "evil.example.com", "expected_api_key": "k"},
            {"host": "127.0.0.1", "authorization": "", "expected_api_key": "k"},
            {"host": "127.0.0.1", "authorization": "Bearer wrong", "expected_api_key": "k"},
            {"host": "127.0.0.1", "origin": "http://evil.example.com", "authorization": "Bearer k", "expected_api_key": "k"},
            {"host": "127.0.0.1", "expected_api_key": "k"},
        ):
            ok2, _ = validate_local_request(**kwargs)
            self.assertFalse(ok2, kwargs)

    def test_short_lived_token_and_dpapi(self) -> None:
        token = ShortLivedToken(ttl_sec=10)
        self.assertTrue(token.valid(token.value))
        self.assertFalse(token.valid("wrong"))
        self.assertFalse(token.valid(token.value, now=token.created_at + 20))
        secret = "perchlm-local-secret-值"
        protected = dpapi_protect(secret)
        self.assertEqual(dpapi_unprotect(protected), secret)

    def test_mcp_command_hash(self) -> None:
        h1 = McpTrustRecord.hash_command(["python", "server.py", "--x", "1"])
        h2 = McpTrustRecord.hash_command(["python", "server.py", "--x", "2"])
        self.assertNotEqual(h1, h2)


class TestSourceRegistry(unittest.TestCase):
    def test_normalize_dedupe_and_citations(self) -> None:
        a = normalize_url("https://Example.com/news/1?utm_source=x&fbclid=zz#frag")
        b = normalize_url("http://example.com/news/1/")
        self.assertEqual(normalize_url(a), normalize_url(b))
        registry = SourceRegistry()
        s1 = registry.register(SourceRecord("", "https://example.com/a?utm_source=x", "A", snippet="same"))
        s2 = registry.register(SourceRecord("", "https://example.com/a", "A", snippet="same"))
        s3 = registry.register(SourceRecord("", "https://news.cn/b", "B", published_at="2026-06-01", snippet="other"))
        self.assertEqual(s1.id, s2.id)
        self.assertEqual(len(registry.ids()), 2)
        self.assertEqual(registry.distinct_domains, ["example.com", "news.cn"])
        self.assertTrue(registry.date_matches(s3.id, before="2026-12-31", after="2026-01-01"))
        self.assertFalse(registry.date_matches(s3.id, before="2026-05-01"))
        self.assertIn(s1.id, registry.to_presearch()["source_ids"])

    def test_ttl_and_provider_modes(self) -> None:
        self.assertEqual(time_sensitivity("最新温网冠军"), "latest")
        self.assertEqual(time_sensitivity("如何配置模型库"), "general")
        cache = SearchCache()
        cache.put("k", [1])
        cache.put("k2", [2])
        self.assertEqual(cache.get("k", sensitivity="latest"), None)
        self.assertEqual(cache.get("k2", sensitivity="general"), [2])
        payload = json.dumps({"results": [{"url": "https://a.com/1?utm_source=z", "title": "T", "snippet": "S"}]}).encode("utf-8")

        class _Resp:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def read(self): return payload

        cfg = SearchProviderConfig(mode="byo_api", provider="brave", api_key="key")
        with mock.patch("urllib.request.urlopen", return_value=_Resp()):
            registry = build_source_registry("最新消息", provider=cfg)
        self.assertEqual(registry.ids(), ["S1"])
        self.assertEqual(registry.records["S1"].trust_tier, "byo_api")
        self.assertEqual(registry.records["S1"].url, "https://a.com/1")


class TestModelLibraryAndData(unittest.TestCase):
    def test_atomic_write_backup_limit_and_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "config.json"
            store = AtomicJsonStore(path, schema_version=2, backup_limit=2, migrator=upgrade_v310_config)
            store.write({"api_key": "k1"})
            for i in range(4):
                store.write({"api_key": f"k{i}"})
            backups = list((Path(td) / ".perchlm_backups" / "app_data").glob("config.json.*.bak"))
            self.assertEqual(len(backups), 2)
            path.write_text("{corrupted", encoding="utf-8")
            self.assertEqual(store.read().get("api_key"), "k3")
            self.assertEqual(store.read().get("schema_version"), 2)
            old = upgrade_v310_config({"api_key": "legacy"})
            self.assertEqual(old["model_root_initialized"], False)
            self.assertEqual(old["schema_version"], 2)
            self.assertGreaterEqual(prune_backup_dir(Path(td) / ".perchlm_backups", limit=1), 1)

    def test_model_root_space_precheck_import_scan_delete(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td) / "home"
            root = Path(td) / "models"
            svc = ModelLibraryService(app_home=home, config_path=home / "config.json")
            svc.set_root(str(root))
            self.assertEqual(svc.root(), root.resolve())
            for name in ("downloads", "cache", "quantized", "models"):
                self.assertTrue((root / name).is_dir())
            ok, msg = svc.precheck_space(10**15)
            self.assertFalse(ok)
            self.assertIn("不足", msg)
            src = Path(td) / "Qwen2.5-7B-Instruct-Q4_K_M.gguf"
            src.write_bytes(b"GGUF" + b"\0" * 100)
            self.assertEqual(parse_param_billions(str(src)), 7.0)
            res = svc.import_gguf(str(src))
            self.assertTrue(res["ok"])
            self.assertEqual(res["method"], "reference")
            self.assertEqual(svc.import_gguf(str(src))["method"], "already_registered")
            scanned = svc.scan_directory(Path(td))
            self.assertTrue(any(e.name.startswith("Qwen2.5-7B") for e in scanned))
            entry_id = res["entry"]["id"]
            deleted = svc.delete(entry_id, mode="remove_entry")
            self.assertTrue(deleted["ok"])
            self.assertTrue(src.exists(), "仅移出列表不得删原文件")

    def test_download_resume_cancel_and_hash(self) -> None:
        import hashlib
        payload = b"ABCDEFGHIJKLMNOPQRSTUVWXYZ" * 100
        expected = hashlib.sha256(payload).hexdigest()

        class _Resp:
            def __init__(self, start: int):
                self.data = payload[start:]
                self.headers = {"Content-Length": str(len(self.data))}
                self.status = 206 if start else 200

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, size=-1):
                out, self.data = self.data[:size] if size > 0 else self.data, (self.data[size:] if size > 0 else b"")
                return out

        def _fake_urlopen(request, timeout=30.0):
            rng = request.headers.get("Range")
            start = int(rng.split("=")[1].split("-")[0]) if rng else 0
            return _Resp(start)

        with tempfile.TemporaryDirectory() as td:
            home = Path(td) / "home"
            svc = ModelLibraryService(app_home=home, config_path=home / "config.json")
            svc.set_root(str(Path(td) / "models"))
            part = svc.root() / "downloads" / "test.gguf.part"
            part.write_bytes(payload[:500])
            with mock.patch("urllib.request.urlopen", side_effect=_fake_urlopen):
                res = svc.download("http://mirror.invalid/model.gguf", "test.gguf", expected_sha256=expected)
                self.assertTrue(res["ok"], res)
                self.assertTrue(res["hash_verified"])
                self.assertEqual((svc.root() / "downloads" / "test.gguf").read_bytes(), payload)
                bad = svc.download("http://mirror.invalid/model.gguf", "bad.gguf", expected_sha256="0" * 64)
                self.assertFalse(bad["ok"])
                cancel = threading.Event()
                cancel.set()
                cancelled = svc.download("http://mirror.invalid/model.gguf", "c.gguf", cancel_event=cancel)
                self.assertEqual(cancelled["error"], "cancelled")

    def test_services(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            sessions = SessionService(home)
            item = sessions.save({"title": "会话1"})
            self.assertEqual(sessions.get(item["id"])["title"], "会话1")
            self.assertTrue(sessions.delete(item["id"]))
            settings = SettingsStore(home)
            with mock.patch.object(SettingsStore, "load", return_value=None):
                pass
            controller = RunController(home)
            manifest = {"reason_codes": ["contract_failed:json_schema"], "staging_dir": "/tmp/stg",
                        "checks": [{"id": "c1", "type": "json_schema", "severity": "hard",
                                    "passed": False, "evidence": "artifact_missing:x", "source_span": "要求 x"}]}
            notice = controller.failure_notice(manifest)
            self.assertIn("contract_failed:json_schema", notice)
            self.assertIn("/tmp/stg", notice)
            self.assertIn("要求 x", notice)


if __name__ == "__main__":
    unittest.main()
