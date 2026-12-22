"""run_manifest.json：契约、台账、检查证据、模型参数、终态与原因码的单一事实记录。"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from perchlm.core.diagnostics import redact_obj, redact_text


def build_run_manifest(
    *,
    run_id: str,
    contract: Any,
    ledger: Sequence[Dict[str, Any]],
    checks: Sequence[Dict[str, Any]],
    status: str,
    reason_codes: Sequence[str],
    strategy: str,
    policy: Dict[str, Any],
    model: Optional[Dict[str, Any]] = None,
    route_reason: str = "",
    staging_dir: str = "",
    workspace_dir: str = "",
    commit_report: Optional[Dict[str, Any]] = None,
    repair_attempts: Optional[List[Dict[str, Any]]] = None,
    timing: Optional[Dict[str, Any]] = None,
    tokens: Optional[Dict[str, Any]] = None,
    security_notices: Optional[List[str]] = None,
) -> Dict[str, Any]:
    contract_dict = contract.to_dict() if hasattr(contract, "to_dict") else dict(contract)
    return {
        "manifest_version": 1,
        "run_id": str(run_id),
        "created_at": dt.datetime.now().isoformat(timespec="seconds"),
        "contract_version": int(contract_dict.get("contract_version") or 1),
        "contract": contract_dict,
        "strategy": str(strategy),
        "policy": dict(policy or {}),
        "route_reason": str(route_reason or ""),
        "ledger": [dict(item) for item in ledger],
        "checks": [dict(item) for item in checks],
        "model": dict(model or {}),
        "status": str(status),
        "reason_codes": [str(code) for code in reason_codes],
        "staging_dir": str(staging_dir),
        "workspace_dir": str(workspace_dir),
        "commit": commit_report,
        "repair_attempts": repair_attempts or [],
        "timing": timing or {},
        "tokens": tokens or {},
        "security_notices": security_notices or [],
        "note": "契约与台账由程序信任根生成；语义类检查仅为 soft；脚本以当前 Windows 账户权限运行，暂存区不是 OS 沙箱。",
    }


def write_run_manifest(run_dir: Path, manifest: Dict[str, Any]) -> Path:
    run_dir = Path(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    path = run_dir / "run_manifest.json"
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return path


def write_sanitized_manifest(run_dir: Path, manifest: Dict[str, Any]) -> Path:
    """诊断包使用脱敏版 manifest（去 API key / 用户名路径）。"""
    run_dir = Path(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    path = run_dir / "run_manifest.sanitized.json"
    sanitized = redact_obj(manifest)
    sanitized["redacted"] = True
    path.write_text(json.dumps(sanitized, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return path


def include_manifest_in_bundle(bundle_zip: Path, manifest_path: Path) -> Path:
    """把脱敏版 manifest 追加到诊断 zip 包。"""
    import zipfile

    data = redact_text(Path(manifest_path).read_text(encoding="utf-8", errors="replace"))
    with zipfile.ZipFile(bundle_zip, "a", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("run_manifest.sanitized.json", data)
    return bundle_zip
