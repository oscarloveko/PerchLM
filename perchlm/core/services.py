"""UI 服务层（任务书目标 I）：页面只做展示/信号转发，业务逻辑在 core 服务里。

- SettingsStore：统一 app_home / config.json 原子读写，聚合安全与模型库设置；
- SessionService：会话 CRUD（原子写 + 备份 + schema_version）；
- RunController：运行 manifest 读取/检查证据展示数据与诊断包导出；
- ModelLibraryService：从 model_library 统一导出。
"""

from __future__ import annotations

import datetime as dt
import json
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from perchlm.core.atomic_store import AtomicJsonStore, prune_backup_dir
from perchlm.core.config import AppConfig, DEFAULT_APP_HOME
from perchlm.core.model_library import ModelLibraryService


class SettingsStore:
    def __init__(self, app_home: Optional[Path] = None) -> None:
        self.app_home = Path(app_home) if app_home is not None else DEFAULT_APP_HOME
        self.store = AtomicJsonStore(self.app_home / "config.json", schema_version=2)

    def load(self) -> AppConfig:
        return AppConfig.load()

    def update(self, **fields: Any) -> Dict[str, Any]:
        from dataclasses import asdict

        current = self.store.read() or asdict(self.load())
        allowed = set(AppConfig.__dataclass_fields__) | {
            "model_root", "model_root_initialized", "workspace_import_whitelist",
            "workspace_require_confirmation", "script_containment",
            "search_source_mode", "search_provider",
        }
        current.update({k: v for k, v in fields.items() if k in allowed})
        self.store.write(current)
        return current

    def prune_backups(self, *, limit: int = 20) -> int:
        return prune_backup_dir(self.app_home / ".perchlm_backups", limit=limit)


class SessionService:
    def __init__(self, app_home: Optional[Path] = None) -> None:
        self.app_home = Path(app_home) if app_home is not None else DEFAULT_APP_HOME
        self.store = AtomicJsonStore(self.app_home / "chat_sessions.json", schema_version=1)

    def list(self) -> List[Dict[str, Any]]:
        data = self.store.read() or {}
        return list(data.get("sessions") or [])

    def get(self, session_id: str) -> Optional[Dict[str, Any]]:
        return next((s for s in self.list() if s.get("id") == session_id), None)

    def save(self, session: Dict[str, Any]) -> Dict[str, Any]:
        item = dict(session)
        item.setdefault("id", uuid.uuid4().hex[:12])
        item.setdefault("created_at", dt.datetime.now().isoformat(timespec="seconds"))
        item["updated_at"] = dt.datetime.now().isoformat(timespec="seconds")
        sessions = [s for s in self.list() if s.get("id") != item["id"]]
        sessions.append(item)
        self.store.write({"sessions": sessions})
        return item

    def delete(self, session_id: str) -> bool:
        sessions = [s for s in self.list() if s.get("id") != session_id]
        if len(sessions) == len(self.list()):
            return False
        self.store.write({"sessions": sessions})
        return True


class RunController:
    """读取 run_manifest.json，为 UI 提供契约/证据/原因码/暂存路径。"""

    def __init__(self, app_home: Optional[Path] = None) -> None:
        self.app_home = Path(app_home) if app_home is not None else DEFAULT_APP_HOME

    def load_manifest(self, run_id_or_path: str) -> Optional[Dict[str, Any]]:
        p = Path(run_id_or_path)
        candidates = [p, self.app_home / "runs" / p.name / "run_manifest.json",
                      self.app_home / "runs" / str(run_id_or_path) / "run_manifest.json"]
        for candidate in candidates:
            if candidate.is_file():
                try:
                    return json.loads(candidate.read_text(encoding="utf-8"))
                except Exception:
                    return None
        return None

    def check_rows(self, manifest: Dict[str, Any]) -> List[Dict[str, Any]]:
        rows = []
        for item in manifest.get("checks") or []:
            rows.append({
                "id": item.get("id"),
                "type": item.get("type"),
                "severity": item.get("severity"),
                "passed": item.get("passed"),
                "evidence": item.get("evidence"),
                "source_span": item.get("source_span"),
                "artifact": item.get("artifact"),
            })
        return rows

    def failure_notice(self, manifest: Dict[str, Any]) -> str:
        failed = [c for c in manifest.get("checks") or [] if c.get("severity") == "hard" and not c.get("passed")]
        if not failed:
            return ""
        reasons = ", ".join(manifest.get("reason_codes") or [])
        lines = [
            f"运行未完成（原因码：{reasons or 'contract_failed'}）。"
            f"正式工作区未修改，暂存路径：{manifest.get('staging_dir') or '无'}"
        ]
        lines.extend(
            f"- {c['id']} {c['type']}：{c.get('evidence')}"
            f"｜依据：{str(c.get('source_span'))[:80]}"
            for c in failed
        )
        return "\n".join(lines)
