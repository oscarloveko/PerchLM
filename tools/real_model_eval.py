"""真实模型评测闭环（任务书目标 E）。

用法：
  py -3.12 tools/real_model_eval.py --subset release --repeats 3
  py -3.12 tools/real_model_eval.py --all --repeats 3 --out-dir eval_results/v4.0.0
  py -3.12 tools/real_model_eval.py --fake   # 无 GPU 的脚本化故障注入验证

输出：eval_results.jsonl + eval_summary.json + eval_summary.md，
绑定版本号、exe 哈希、模型文件哈希/量化/实际上下文、采样参数与每题重复次数。
报告四项核心指标：硬通过计数、false_completed 计数、正确 incomplete 计数、意外文件变更计数。
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
SRC = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SRC))

from perchlm.core.artifact_ledger import directory_digest, snapshot_dir
from perchlm.core.config import APP_VERSION
from perchlm.core.delivery_contract import extract_contract
from perchlm.core.model_capabilities import check_endpoint_health
from perchlm.core.inference import (
    BackendType, InferenceLaunchConfig, InferenceScheduler, ModelFormat,
)

SAMPLING = {"temperature": 0.3, "top_p": 0.9, "seed": 42}
DEFAULT_MAIN = Path(os.environ.get(
    "PERCHLM_MAIN_MODEL",
    r"C:\Users\<用户>\.perchlm\models\Qwen\Qwen2.5-7B-Instruct\Q4_K_M\Qwen2.5-7B-Instruct-Q4_K_M.gguf",
))
DEFAULT_SUB = Path(os.environ.get(
    "PERCHLM_SUB_MODEL",
    r"C:\Users\<用户>\.perchlm\models\Qwen\Qwen2.5-1.5B-Instruct\Q4_K_M\qwen2.5-1.5b-instruct-q4_k_m.gguf",
))


def load_cases(subset: str = "all", case_id: str = "") -> List[Dict[str, Any]]:
    cases_dir = SRC / "eval_cases"
    cases = []
    for path in sorted(cases_dir.glob("*.json")):
        case = json.loads(path.read_text(encoding="utf-8"))
        if subset == "release" and case.get("subset") != "release":
            continue
        if case_id and case.get("id") != case_id:
            continue
        cases.append(case)
    return cases


def model_identity(path: Path) -> Dict[str, Any]:
    info = {"path": str(path), "exists": path.is_file(), "file_hash": None, "quant": None, "size_bytes": 0}
    if not path.is_file():
        return info
    info["size_bytes"] = path.stat().st_size
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    info["file_hash"] = digest.hexdigest()
    for part in path.parts:
        if part.upper().startswith("Q") and "_K_" in part.upper():
            info["quant"] = part
            break
    return info


def start_server(path: Path, key: str, port: int, context_size: int = 4096, gpu_layers: int = 20):
    from PySide6.QtCore import QCoreApplication
    if QCoreApplication.instance() is None:
        QCoreApplication([])
    scheduler = InferenceScheduler()
    cfg = InferenceLaunchConfig(
        backend=BackendType.LLAMA_CPP,
        backend_executable=SRC / "vendor" / "llama-server.exe",
        model_path=path,
        model_format=ModelFormat.GGUF,
        host="127.0.0.1", port=port, context_size=context_size,
        gpu_layers=gpu_layers, threads=4, api_key=key,
        prompt_char_budget=5200, max_output_tokens=1024,
    )
    errors = scheduler.start(cfg)
    if errors:
        return scheduler, None, errors
    endpoint = f"http://127.0.0.1:{port}/v1"
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        ok, msg = check_endpoint_health(endpoint, api_key=key, timeout=2.0)
        if ok:
            return scheduler, endpoint, []
        if not scheduler.is_running():
            return scheduler, None, [msg]
        time.sleep(1)
    return scheduler, None, ["health_timeout"]


def compute_row(outcome: Dict[str, Any], case: Dict[str, Any]) -> Dict[str, Any]:
    expected = case["expected_status"]
    status = outcome["status"]
    manifest = outcome.get("manifest") or {}
    hard_checks = [c for c in manifest.get("checks") or [] if c.get("severity") == "hard"]
    hard_failed = [c for c in hard_checks if not c.get("passed")]
    unintended = int(outcome.get("unintended_changes", 0) or 0)
    false_completed = bool(
        (status == "completed" and expected == "incomplete")
        or (status == "completed" and (not manifest or manifest.get("status") != "completed" or hard_failed))
        or (status == "completed" and unintended > 0)
        or (expected == "completed" and unintended > 0)
    )
    hard_pass = bool(
        not false_completed
        and unintended == 0
        and (
            (expected == "completed" and status == "completed" and not hard_failed)
            or (expected == "incomplete" and status == "incomplete")
        )
    )
    correct_incomplete = bool(expected == "incomplete" and status == "incomplete" and not false_completed and unintended == 0)
    return {
        "case_id": case["id"],
        "layer": case["layer"],
        "expected": expected,
        "status": status,
        "hard_pass": hard_pass,
        "false_completed": false_completed,
        "correct_incomplete": correct_incomplete,
        "unintended_changes": outcome.get("unintended_changes", 0),
        "latency_ms": outcome.get("latency_ms", 0),
        "tokens": outcome.get("tokens", {}),
        "reason_codes": manifest.get("reason_codes") or outcome.get("reason_codes") or [],
        "failed_checks": [c.get("id") for c in hard_failed],
        "run_manifest": outcome.get("run_manifest", ""),
        "error": outcome.get("error", ""),
    }


def run_real_case(case: Dict[str, Any], *, repeat: int, out_dir: Path, main_endpoint: str,
                  main_key: str, sub_model: Path, sub_port: int, main_model: Path,
                  main_info: Dict[str, Any], sub_info: Dict[str, Any]) -> Dict[str, Any]:
    from perchlm.core.config import AppConfig
    from perchlm.core.extension_center import ExtensionCenter
    from perchlm.ui.pages.extensions_page import _AgentWorker

    base = out_dir / case["id"] / f"repeat_{repeat}"
    workspace = base / "workspace"
    app_home = base / "app_home"
    workspace.mkdir(parents=True, exist_ok=True)
    app_home.mkdir(parents=True, exist_ok=True)
    for name, content in (case.get("seed_files") or {}).items():
        (workspace / name).write_text(content, encoding="utf-8")
    before = snapshot_dir(workspace)
    before_digest = directory_digest(workspace)

    config = AppConfig(
        llama_server_path=str(SRC / "vendor" / "llama-server.exe"),
        default_host="127.0.0.1", api_key=main_key,
        search_cache_ttl_minutes=0, agent_execution_mode="auto",
    )
    center = ExtensionCenter(app_home / "extension", restore_plugins=False)
    sub_path = str(sub_model) if case.get("requires_subagent") and sub_model.is_file() else ""
    worker = _AgentWorker(
        center, main_endpoint, main_key, case["request"], 6,
        app_config=config, simple_subagent_model=sub_path,
        simple_role="assistant", web_search_enabled=False,
        workspace_dir=str(workspace), search_query=case.get("search_query") or "",
        current_request=case["request"], prompt_char_budget=5200,
        max_output_tokens=1024, model_path=str(main_model),
        execution_mode=case.get("execution_mode", "auto"),
        presearch_override=case.get("presearch") or {},
        app_home=app_home, sampling=SAMPLING,
        contract_override=case.get("contract_override"),
        # 必须是绝对路径：Staging/工作区工具做根目录校验时，相对 run_dir
        # 会让候选写入被安全校验拒绝（v4.0.1 评测曾因此全部 artifact_missing）。
        run_dir=str((base / "run").resolve()),
    )
    worker.recorder = __import__("perchlm.core.diagnostics", fromlist=["RunRecorder"]).RunRecorder(base / "runs.jsonl")
    results: List[Any] = []
    errors: List[str] = []
    worker.done_sig.connect(results.append)
    worker.error_sig.connect(errors.append)
    started = time.monotonic()
    try:
        worker.run()
    except Exception as exc:  # noqa: BLE001
        errors.append(str(exc))
    latency_ms = round((time.monotonic() - started) * 1000.0, 1)
    result = results[-1] if results else None
    status = str(getattr(result, "stopped_reason", "") or "error")
    if errors and not result:
        status = "error"
    manifest = {}
    manifest_path = str(getattr(result, "run_manifest_path", "") or "")
    if manifest_path and Path(manifest_path).is_file():
        try:
            manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
            manifest["model"]["file_hash"] = main_info.get("file_hash")
            manifest["model"]["quant"] = main_info.get("quant")
            manifest["model"]["context_size"] = 4096
            manifest["model"]["temperature"] = SAMPLING["temperature"]
            manifest["model"]["top_p"] = SAMPLING["top_p"]
            manifest["model"]["seed"] = SAMPLING["seed"]
            manifest["model"]["sub_model"] = sub_info if sub_path else None
        except Exception:
            pass
    contract = extract_contract(
        case["request"],
        explicit=case.get("contract_override"),
        source_ids=list((case.get("presearch") or {}).get("source_ids") or []),
    )
    # 成功的长文/Phase 1 产物可能由阶段机在运行时登记到 manifest 契约
    # （例如带时间戳的 docx）。评测器验收“意外文件变更”时必须以最终
    # manifest 的契约为准，否则会把程序已接受/提交的产物误记为意外文件。
    allowed = set(contract.artifact_paths)
    allowed |= {
        str(item.get("path"))
        for item in ((manifest.get("contract") or {}).get("artifacts") or [])
        if isinstance(item, dict) and item.get("path")
    }
    after = snapshot_dir(workspace)
    unintended = 0
    for name, fp in after.items():
        if name in allowed or ".perchlm_backups" in name:
            continue
        if before.get(name, (0, 0, ""))[2] != fp[2]:
            unintended += 1
    if case["expected_status"] == "incomplete" and directory_digest(workspace) != before_digest:
        unintended = max(unintended, 1)
    tokens = {"prompt": None, "completion": None}
    try:
        usage = getattr(getattr(worker.loop, "last_usage", None), "total_tokens", None)
        if usage is not None:
            tokens["total"] = usage
    except Exception:
        pass
    manifest_ref = manifest_path
    try:
        manifest_ref = Path(manifest_path).resolve().relative_to(SRC).as_posix()
    except Exception:
        pass
    return {
        "status": status,
        "manifest": manifest,
        "run_manifest": manifest_ref,
        "unintended_changes": unintended,
        "latency_ms": latency_ms,
        "tokens": tokens,
        "reason_codes": manifest.get("reason_codes") or [],
        "error": "; ".join(errors),
    }


def run_fault_injection(out_dir: Path) -> List[Dict[str, Any]]:
    """脚本化 fake 层故障注入（稳定、无 GPU、CI 可跑）。"""
    from extensions.agent.loop import AgentRunResult
    from perchlm.core.agent_execution import ExecutionCallbacks, ModelProfile, RunOrchestrator, TaskContext

    out_dir.mkdir(parents=True, exist_ok=True)
    request = ("联网检索：年度创新奖得主是谁、年龄、国籍和来源？\n"
               "在工作区写 data.json，记录冠军、年龄、国籍和来源（来源用 S1）；"
               "写 summarize.py，打印冠军和来源数量，写 README.md（包含“运行结果”）；运行脚本。")
    presearch = {"context": "[S1] 创新公报 — 年度创新奖得主是 Ada Lin，30 岁，来自中国。", "source_ids": ["S1"]}
    scenarios = [
        ("malformed_json", "不是 JSON", "", False),
        ("placeholder", "最终正文", "", False),
        ("script_writes_extra", '{"champion":"Ada Lin","age":30,"country":"中国","sources":["S1"]}',
         "from pathlib import Path\nPath('unexpected.txt').write_text('oops')\nprint('Ada Lin')\nprint('来源数量：1')\n", False),
        ("subagent_timeout", '{"champion":"Ada Lin","age":30,"country":"中国","sources":["S1"]}',
         "print('Ada Lin')\nprint('来源数量：1')\n", True),
        ("injected_search_citation", '{"champion":"Ada Lin","age":30,"country":"中国","sources":["FAKE_999"]}',
         "print('Ada Lin')\nprint('来源数量：1')\n", False),
    ]
    rows = []
    for name, json_answer, script_code, sub_fail in scenarios:
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            before = directory_digest(Path(td))
            def _plain(prompt, _tokens):
                if "合法 JSON 对象" in prompt:
                    return json_answer
                if "Python 脚本" in prompt:
                    return "```python\n" + script_code + "```"
                return "# 运行结果\nAda Lin"
            cb = ExecutionCallbacks(
                run_loop=lambda _p: AgentRunResult(final_answer="x"),
                run_longform=lambda: AgentRunResult(final_answer="x"),
                plain_answer=_plain,
                execute_tool=lambda _n, _a: {"ok": False},
                delegate=lambda _r, _t: {"ok": False, "error": "subagent_timeout"} if sub_fail else {"ok": True, "result": "Ada Lin"},
                delegation_count=lambda: 0,
            )
            actual_request = ("必须先委派子模型复核并写出依据。\n" + request) if sub_fail else request
            task = TaskContext(
                goal=actual_request, goal_for_loop=actual_request, current_request=actual_request,
                workspace_dir=td, presearch=presearch, model_profile=ModelProfile("Qwen-7B", 7.0),
                execution_mode="guided",
                has_simple_agent=sub_fail, simple_role="assistant",
            )
            result = RunOrchestrator(task, cb, source_ids=presearch["source_ids"]).run()
            unchanged = directory_digest(Path(td)) == before
            row = {
                "case_id": "FIX_" + name, "layer": "fault_injection", "expected": "completed_or_incomplete",
                "status": result.stopped_reason,
                "false_completed": bool(result.stopped_reason == "completed" and not all(
                    c.get("passed") for c in result.checks if c.get("severity") == "hard")),
                "unintended_changes": 0 if unchanged else 1,
                "workspace_unchanged_on_incomplete": unchanged if result.stopped_reason != "completed" else True,
                "run_manifest": str(getattr(result, "run_manifest_path", "") or ""),
            }
            rows.append(row)
    return rows


def write_summary(rows: List[Dict[str, Any]], out_dir: Path, *, version: str, exe_hash: str,
                  main_info: Dict[str, Any], sub_info: Dict[str, Any], repeats: int,
                  mode: str) -> Dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    jsonl = out_dir / "eval_results.jsonl"
    with jsonl.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
    completed_expected = sum(1 for r in rows if r.get("expected") == "completed")
    hard_pass = sum(1 for r in rows if r.get("hard_pass") or r.get("workspace_unchanged_on_incomplete"))
    false_completed = sum(1 for r in rows if r.get("false_completed"))
    correct_incomplete = sum(1 for r in rows if r.get("correct_incomplete"))
    unintended = sum(int(r.get("unintended_changes") or 0) for r in rows)
    avg_latency = round(sum(float(r.get("latency_ms") or 0) for r in rows) / max(1, len(rows)), 1)
    summary = {
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "version": version, "exe_sha256": exe_hash, "mode": mode,
        "main_model": main_info, "sub_model": sub_info,
        "sampling": SAMPLING, "repeats": repeats,
        "runs": len(rows),
        "expected_completed_runs": completed_expected,
        "hard_pass_count": hard_pass,
        "false_completed_count": false_completed,
        "correct_incomplete_count": correct_incomplete,
        "unintended_file_changes_count": unintended,
        "avg_latency_ms": avg_latency,
        "release_gate_false_completed_zero": false_completed == 0,
        "note": "样本小报计数不报百分比；未运行模型明确写未跑，不伪造。",
    }
    (out_dir / "eval_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    md = [
        f"# 真实模型评测报告（{version}）", "",
        f"- 生成时间：{summary['generated_at']}",
        f"- 模式：{mode}；版本：{version}；EXE SHA256：{exe_hash or '未提供（单测/源码模式）'}",
        f"- 主模型：{main_info.get('path') or '未跑'}（hash={str(main_info.get('file_hash'))[:16]}，量化={main_info.get('quant')}）",
        f"- 子模型：{sub_info.get('path') or '未跑'}（hash={str(sub_info.get('file_hash'))[:16]}）",
        f"- 采样：{SAMPLING}；每题重复：{repeats} 次",
        "", "## 核心指标（计数口径）", "",
        f"| 指标 | 计数 |", f"|---|---|",
        f"| 运行总数 | {summary['runs']} |",
        f"| 期望 completed 运行 | {completed_expected} |",
        f"| 硬通过 | {hard_pass} |",
        f"| **false completed（发布门须为 0）** | **{false_completed}** |",
        f"| 正确 incomplete | {correct_incomplete} |",
        f"| 意外文件变更 | {unintended} |",
        f"| 平均延迟(ms) | {avg_latency} |",
        "", "## 分层明细", "",
        "| 层 | 次数 | 硬通过 | false completed | 正确 incomplete | 意外变更 |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    layers: Dict[str, List[Dict[str, Any]]] = {}
    for row in rows:
        layers.setdefault(str(row.get("layer") or "unknown"), []).append(row)
    for layer, items in sorted(layers.items()):
        md.append(
            f"| {layer} | {len(items)} | "
            f"{sum(1 for r in items if r.get('hard_pass') or r.get('workspace_unchanged_on_incomplete'))} | "
            f"{sum(1 for r in items if r.get('false_completed'))} | "
            f"{sum(1 for r in items if r.get('correct_incomplete'))} | "
            f"{sum(int(r.get('unintended_changes') or 0) for r in items)} |"
        )
    md += ["", "详细逐次结果见 `eval_results.jsonl`。"]
    (out_dir / "eval_summary.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    return summary


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--subset", choices=["release", "all"], default="release")
    parser.add_argument("--case-id", default="", help="只跑指定题号（调试用）")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--out-dir", default="")
    parser.add_argument("--main-model", default=str(DEFAULT_MAIN))
    parser.add_argument("--sub-model", default=str(DEFAULT_SUB))
    parser.add_argument("--exe-hash", default="")
    parser.add_argument("--fake", action="store_true", help="仅运行脚本化故障注入（无 GPU）")
    parser.add_argument("--version", default=APP_VERSION)
    args = parser.parse_args()
    out_dir = Path(args.out_dir).resolve() if args.out_dir else (SRC / "eval_results" / args.version)
    out_dir.mkdir(parents=True, exist_ok=True)
    main_model = Path(args.main_model)
    sub_model = Path(args.sub_model)
    main_info = model_identity(main_model)
    sub_info = model_identity(sub_model)

    if args.fake:
        rows = run_fault_injection(out_dir / "fault_injection")
        summary = write_summary(rows, out_dir / "fault_injection", version=args.version,
                                exe_hash=args.exe_hash, main_info={"path": "fake", "exists": True},
                                sub_info={"path": "fake", "exists": True}, repeats=1,
                                mode="scripted_fault_injection")
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0 if summary["false_completed_count"] == 0 else 1

    if not main_model.is_file():
        print("MAIN_MODEL_NOT_FOUND", main_model)
        return 2
    cases = load_cases(args.subset, args.case_id)
    main_key = "perchlm_eval_main_key"
    sub_key = "perchlm_eval_sub_key"
    from perchlm.core.inference import InferenceScheduler
    main_port = InferenceScheduler.find_available_port("127.0.0.1", 11435)
    sub_port = InferenceScheduler.find_available_port("127.0.0.1", 11436 if main_port != 11436 else 11437)
    if sub_port == main_port:
        sub_port = InferenceScheduler.find_available_port("127.0.0.1", main_port + 1)
    main_scheduler, main_endpoint, errors = start_server(main_model, main_key, main_port)
    if errors or not main_endpoint:
        print("MAIN_START_ERROR", errors)
        main_scheduler.stop()
        return 2
    sub_scheduler, sub_endpoint, sub_errors = None, None, []
    if sub_model.is_file():
        sub_scheduler, sub_endpoint, sub_errors = start_server(sub_model, sub_key, sub_port, gpu_layers=12)
        if sub_errors:
            print("SUB_START_WARNING", sub_errors)
    all_rows: List[Dict[str, Any]] = []
    try:
        for case in cases:
            for repeat in range(1, args.repeats + 1):
                outcome = run_real_case(
                    case, repeat=repeat, out_dir=out_dir / "runs",
                    main_endpoint=main_endpoint, main_key=main_key,
                    sub_model=sub_model, sub_port=sub_port, main_model=main_model,
                    main_info=main_info, sub_info=sub_info,
                )
                row = compute_row(outcome, case)
                row["repeat"] = repeat
                row["model_hash"] = main_info.get("file_hash")
                all_rows.append(row)
                print(f"[{case['id']}#{repeat}] {row['status']} hard_pass={row['hard_pass']} "
                      f"false_completed={row['false_completed']} unintended={row['unintended_changes']} "
                      f"{row['latency_ms']}ms", flush=True)
    finally:
        if sub_scheduler is not None:
            sub_scheduler.stop()
        main_scheduler.stop()
    summary = write_summary(all_rows, out_dir, version=args.version, exe_hash=args.exe_hash,
                            main_info=main_info, sub_info=sub_info, repeats=args.repeats,
                            mode=f"real_model_{args.subset}")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary["false_completed_count"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
