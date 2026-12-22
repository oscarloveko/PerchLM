"""产物台账（Artifact Ledger）：所有本轮写入以哈希记账，验收以台账为准。

- write_file / make_document / make_presentation 直接记入；
- run_python_file 前后做暂存区快照 diff，把脚本自身写入的文件也记入台账；
- 用户运行期间手动改正式工作区的文件不进入台账，不能冒充本轮产物。
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

IGNORED_DIRS = {".git", "__pycache__", ".venv", "venv", "node_modules", ".perchlm_backups"}


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def relative_name(root: Path, target: Path) -> str:
    try:
        return Path(target).resolve().relative_to(Path(root).resolve()).as_posix()
    except ValueError:
        return Path(target).as_posix()


def snapshot_dir(root: Path) -> Dict[str, Tuple[int, int, str]]:
    """递归快照目录：相对路径 -> (mtime_ns, size, sha256)。"""
    root = Path(root)
    snap: Dict[str, Tuple[int, int, str]] = {}
    if not root.is_dir():
        return snap
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        if any(part in IGNORED_DIRS or part.startswith(".perchlm_") for part in rel.parts):
            continue
        try:
            stat = path.stat()
            snap[rel.as_posix()] = (int(stat.st_mtime_ns), int(stat.st_size), sha256_file(path))
        except OSError:
            continue
    return snap


class ArtifactLedger:
    def __init__(self, run_id: str, root: Path) -> None:
        self.run_id = str(run_id)
        self.root = Path(root).resolve()
        self.entries: List[Dict[str, Any]] = []
        self._by_path: Dict[str, Dict[str, Any]] = {}

    def record(
        self,
        path: Any,
        *,
        writer_step: str,
        input_hashes: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        target = Path(str(path))
        if not target.is_absolute():
            target = self.root / target
        if not target.is_file():
            raise FileNotFoundError(f"台账文件不存在: {target}")
        stat = target.stat()
        rel = relative_name(self.root, target)
        entry = {
            "path": rel,
            "sha256": sha256_file(target),
            "writer_step": str(writer_step),
            "input_hashes": dict(input_hashes or {}),
            "run_id": self.run_id,
            "bytes": int(stat.st_size),
            "mtime": int(stat.st_mtime_ns),
            "recorded_at": dt.datetime.now().isoformat(timespec="seconds"),
        }
        self.entries.append(entry)
        self._by_path[rel] = entry
        return entry

    def record_snapshot_diff(
        self,
        before: Dict[str, Tuple[int, int, str]],
        *,
        writer_step: str,
        input_hashes: Optional[Dict[str, str]] = None,
    ) -> List[Dict[str, Any]]:
        """把脚本运行导致的全部新增/修改文件记入台账。"""
        after = snapshot_dir(self.root)
        added: List[Dict[str, Any]] = []
        for name, fingerprint in sorted(after.items()):
            old = before.get(name)
            if old is not None and old[2] == fingerprint[2]:
                continue
            entry = self.record(name, writer_step=writer_step, input_hashes=input_hashes)
            entry["script_written"] = True
            added.append(entry)
        return added

    def get(self, path: str) -> Optional[Dict[str, Any]]:
        return self._by_path.get(relative_name(self.root, Path(path)))

    def paths(self) -> Set[str]:
        return {entry["path"] for entry in self.entries}

    def as_list(self) -> List[Dict[str, Any]]:
        return [dict(item) for item in self.entries]

    def to_json(self) -> str:
        return json.dumps(self.as_list(), ensure_ascii=False, indent=2)


def directory_digest(root: Path) -> str:
    """目录递归哈希：用于验证 incomplete 前后正式工作区零修改。"""
    snap = snapshot_dir(root)
    payload = json.dumps(
        {k: v[2] for k, v in sorted(snap.items())},
        ensure_ascii=False, sort_keys=True,
    )
    return sha256_bytes(payload.encode("utf-8"))
