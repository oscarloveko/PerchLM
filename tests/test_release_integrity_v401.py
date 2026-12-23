"""v4.0.1 交付回归：发布门计数、评测留证、SHA 与版本绑定。"""

from __future__ import annotations

import json
import re
import tempfile
import unittest
from pathlib import Path

from tools import build_release_v400
from perchlm.core.config import APP_VERSION
from perchlm.core.delivery_contract import ContractCheck, _check_json_schema, load_lexicon


class TestReleaseIntegrity(unittest.TestCase):
    def test_release_gate_uses_last_summary_not_fake_gateway(self) -> None:
        stdout = (
            "SUMMARY: 13/13 PASS\n"
            "PASS unit_tests\nPASS fake_gateway_acceptance\nPASS fault_injection_eval\n"
            "RELEASE GATE SUMMARY: 3/3 PASS\n"
        )
        self.assertEqual(build_release_v400.extract_release_gate_summary(stdout), "3/3 PASS")
        self.assertEqual(build_release_v400.extract_release_gate_summary(""), "unknown")

    def test_release_script_has_sha_selfcheck_and_normalized_eval_copy(self) -> None:
        src = Path(build_release_v400.__file__).read_text(encoding="utf-8")
        self.assertIn("SHA256SUMS 生成后自检失败", src)
        self.assertIn('report_dir / eval_name', src)
        self.assertIn('source_root / "eval_results" / eval_name', src)
        self.assertIn("eval_binding_ok", src)
        self.assertIn("git_history.bundle", src)
        # 每次随机/渲染的截图不能进入源码包，否则哈希会在 UI 冒烟后漂移。
        self.assertIn('"ui_shots"', src)

    def test_version_is_patched_after_delivery_fixes(self) -> None:
        import re as _re
        _nums = [int(x) for x in _re.findall(r"\d+", APP_VERSION)[:3]]
        self.assertGreaterEqual(tuple(_nums), (4, 0, 1))

    def test_real_eval_rows_archive_manifest_inside_eval_dir(self) -> None:
        src = (Path(__file__).resolve().parents[1] / "tools" / "real_model_eval.py").read_text(encoding="utf-8")
        self.assertIn('run_dir=str((base / "run").resolve())', src)
        self.assertIn('manifest_path = str(getattr(result, "run_manifest_path", "") or "")', src)

    def test_default_orchestrator_run_dir_uses_app_home(self) -> None:
        src = (Path(__file__).resolve().parents[1] / "perchlm" / "core" / "agent_execution.py").read_text(encoding="utf-8")
        self.assertIn('_Path(self.app_home) / "runs" / self.run_id', src)

    def test_contradictory_field_equals_contract_can_never_pass(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "required_result.json").write_text('{"result": 42}', encoding="utf-8")
            lex = load_lexicon()
            empty = ContractCheck("ic3", "json_schema", "hard", "required_result.json", "为空", {"field_equals": {"result": ""}})
            number = ContractCheck("ic4", "json_schema", "hard", "required_result.json", "等于42", {"field_equals": {"result": 42}})
            self.assertFalse(_check_json_schema(empty, root, lex)[0])
            self.assertTrue(_check_json_schema(number, root, lex)[0])
            (root / "required_result.json").write_text('{"result": ""}', encoding="utf-8")
            self.assertTrue(_check_json_schema(empty, root, lex)[0])
            self.assertFalse(_check_json_schema(number, root, lex)[0])


if __name__ == "__main__":
    unittest.main()
