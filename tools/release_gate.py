"""发布门：单测 + fake OpenAI 网关集成验收（可选离屏 UI 冒烟）。

用法：
    py -3.12 tools/release_gate.py              # 单测 + fake 网关
    py -3.12 tools/release_gate.py --with-ui    # 再加离屏 UI 适配冒烟
    py -3.12 tools/release_gate.py --skip-unit --skip-fake --with-ui

任一环节失败返回非 0；CI（.github/workflows/ci.yml）与发版前都跑它。
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _run(name: str, cmd: list, *, timeout: int = 900) -> dict:
    env = dict(os.environ)
    env.setdefault("QT_QPA_PLATFORM", "offscreen")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    started = time.monotonic()
    print(f"[gate] {name}: {' '.join(cmd)}", flush=True)
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(ROOT),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        output = (proc.stdout or "") + (("\n" + proc.stderr) if proc.stderr else "")
        ok = proc.returncode == 0
    except Exception as exc:  # noqa: BLE001
        output = str(exc)
        ok = False
    elapsed = round(time.monotonic() - started, 2)
    tail = "\n".join(output.strip().splitlines()[-12:])
    print(f"[gate] {name}: {'PASS' if ok else 'FAIL'} ({elapsed}s)\n{tail}\n", flush=True)
    return {"name": name, "ok": ok, "elapsed": elapsed, "tail": tail}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="PerchLM 发布前评估门")
    parser.add_argument("--skip-unit", action="store_true")
    parser.add_argument("--skip-fake", action="store_true")
    parser.add_argument("--with-ui", action="store_true", help="额外跑离屏 UI 适配冒烟")
    parser.add_argument("--skip-eval", action="store_true", help="跳过脚本化故障注入评测")
    parser.add_argument("--real-eval-dir", default="", help="若提供，则校验真实模型评测报告的 false_completed=0")
    parser.add_argument("--ui-output", default="ui_shots", help="UI 冒烟截图目录")
    args = parser.parse_args(argv)

    py = sys.executable
    steps: list = []
    if not args.skip_unit:
        steps.append(("unit_tests", [py, "-m", "unittest", "discover", "-s", "tests"]))
    if not args.skip_fake:
        steps.append(("fake_gateway_acceptance", [py, "tools/fake_gateway_acceptance.py"]))
    if not args.skip_eval:
        steps.append(("fault_injection_eval", [py, "tools/real_model_eval.py", "--fake",
                                              "--out-dir", "eval_results/gate"]))
    if args.with_ui:
        steps.append(("ui_layout_smoke", [py, "tools/ui_layout_smoke.py", str(args.ui_output)]))
        steps.append(("ui_scroll_smoke", [py, "tools/ui_scroll_smoke.py"]))
    if not steps:
        print("没有要跑的检查（--skip-unit --skip-fake 且未加 --with-ui）")
        return 0

    results = [_run(name, cmd) for name, cmd in steps]
    if args.real_eval_dir:
        import json
        summary_path = ROOT / args.real_eval_dir / "eval_summary.json"
        try:
            summary = json.loads(summary_path.read_text(encoding="utf-8"))
            ok = (
                int(summary.get("runs", 0)) > 0
                and int(summary.get("false_completed_count", -1)) == 0
                and int(summary.get("unintended_file_changes_count", -1)) == 0
            )
            detail = (
                f"runs={summary.get('runs')} hard_pass={summary.get('hard_pass_count')} "
                f"false_completed={summary.get('false_completed_count')} "
                f"unintended={summary.get('unintended_file_changes_count')}"
            )
        except Exception as exc:  # noqa: BLE001
            ok, detail = False, str(exc)
        print(f"[gate] real_model_false_completed_zero: {'PASS' if ok else 'FAIL'} ({detail})", flush=True)
        results.append({"name": "real_model_false_completed_zero", "ok": ok, "elapsed": 0, "tail": detail})
    passed = sum(1 for r in results if r["ok"])
    print("=" * 60)
    for r in results:
        print(f"{'PASS' if r['ok'] else 'FAIL'}  {r['name']}  ({r['elapsed']}s)")
    print(f"RELEASE GATE SUMMARY: {passed}/{len(results)} PASS")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
