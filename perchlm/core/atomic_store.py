"""数据原子写与备份保留（任务书目标 G7 / H）。

config.json / chat_sessions.json / model_index.json 等单 JSON 文件统一：
临时文件 -> fsync -> os.replace，保留带上限的备份，带 schema_version；
损坏/中断时从最近有效备份恢复，并从旧版本升级字段。
"""

from __future__ import annotations

import datetime as dt
import json
import os
import shutil
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional


class AtomicJsonStore:
    def __init__(
        self,
        path: Path,
        *,
        schema_version: int = 1,
        backup_limit: int = 5,
        migrator: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None,
    ) -> None:
        self.path = Path(path)
        self.schema_version = int(schema_version)
        self.backup_limit = max(1, int(backup_limit))
        self.migrator = migrator
        self.backup_dir = self.path.parent / ".perchlm_backups" / "app_data"

    def _backup(self) -> Optional[Path]:
        if not self.path.is_file():
            return None
        try:
            self.backup_dir.mkdir(parents=True, exist_ok=True)
            stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
            target = self.backup_dir / f"{self.path.name}.{stamp}.bak"
            shutil.copy2(self.path, target)
            self._prune_backups()
            return target
        except Exception:
            return None

    def _prune_backups(self) -> None:
        if not self.backup_dir.is_dir():
            return
        items = sorted(self.backup_dir.glob(f"{self.path.name}.*.bak"), key=lambda p: p.stat().st_mtime_ns)
        for old in items[: max(0, len(items) - self.backup_limit)]:
            try:
                old.unlink()
            except OSError:
                pass

    def write(self, data: Dict[str, Any]) -> Path:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = dict(data)
        payload.setdefault("schema_version", self.schema_version)
        self._backup()
        tmp = self.path.with_name(self.path.name + f".tmp_{os.getpid()}")
        try:
            with tmp.open("w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, self.path)
            last_good = self.backup_dir / f"{self.path.name}.last_good"
            try:
                last_good.parent.mkdir(parents=True, exist_ok=True)
                last_good.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            except Exception:
                pass
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass
        return self.path

    def read(self) -> Dict[str, Any]:
        """读取；主文件损坏时自动从最近有效备份恢复。"""
        if self.path.is_file():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return self._migrate(data)
            except Exception:
                pass
        recovered = self.recover_from_backup()
        if recovered is not None:
            return recovered
        return {}

    def recover_from_backup(self) -> Optional[Dict[str, Any]]:
        if not self.backup_dir.is_dir():
            return None
        last_good = self.backup_dir / f"{self.path.name}.last_good"
        if last_good.is_file():
            try:
                data = json.loads(last_good.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    migrated = self._migrate(data)
                    self.write(migrated)
                    return migrated
            except Exception:
                pass
        items = sorted(self.backup_dir.glob(f"{self.path.name}.*.bak"), key=lambda p: p.stat().st_mtime_ns, reverse=True)
        for item in items:
            try:
                data = json.loads(item.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    migrated = self._migrate(data)
                    self.write(migrated)
                    return migrated
            except Exception:
                continue
        return None

    def _migrate(self, data: Dict[str, Any]) -> Dict[str, Any]:
        version = int(data.get("schema_version") or 1)
        if version < self.schema_version:
            if self.migrator is not None:
                data = self.migrator(data)
            data["schema_version"] = self.schema_version
        return data


def upgrade_v310_config(data: Dict[str, Any]) -> Dict[str, Any]:
    """v3.1.0 配置升级到 v4.0.0：补 model_root / 安全与契约字段，不覆盖用户已有值。"""
    from perchlm.core.config import DEFAULT_APP_HOME

    upgraded = dict(data)
    upgraded.setdefault("model_root", str(DEFAULT_APP_HOME / "models"))
    upgraded.setdefault("model_root_initialized", False)
    upgraded.setdefault("workspace_import_whitelist", True)
    upgraded.setdefault("workspace_require_confirmation", False)
    upgraded.setdefault("script_containment", "job_object")
    upgraded.setdefault("search_source_mode", "builtin_experimental")
    upgraded.setdefault("search_provider", "builtin")
    upgraded.setdefault("agent_execution_mode", "auto")
    upgraded["schema_version"] = 2
    return upgraded


def prune_backup_dir(root: Path, *, limit: int = 20, max_age_days: int = 30) -> int:
    """限制 .perchlm_backups 文件数量与保留天数；不清用户业务文件。"""
    root = Path(root)
    if not root.is_dir():
        return 0
    cutoff = dt.datetime.now().timestamp() - max_age_days * 86400
    files = sorted((p for p in root.rglob("*.bak") if p.is_file()), key=lambda p: p.stat().st_mtime_ns)
    expired = {p for p in files if p.stat().st_mtime < cutoff}
    keep_newest = set(files[-limit:]) if limit > 0 else set()
    targets = [p for p in files if p in expired or p not in keep_newest]
    removed = 0
    for path in targets:
        try:
            path.unlink()
            removed += 1
        except OSError:
            pass
    return removed
