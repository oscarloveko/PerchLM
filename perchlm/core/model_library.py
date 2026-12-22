"""模型库全链路（任务书目标 G）：model_root 单一事实源、下载/导入/扫描/迁移/删除。

- 首次启动选择根目录（默认推荐容量最大的非系统固定盘），同卷临时/缓存/量化目录；
- 下载前空间预检（临时 + 成品 + 余量），HTTP Range 断点续传，暂停/取消，镜像回退，
  SHA256 强制校验（无官方可信哈希时明确标 unverified，不假装校验通过）；
- 导入已有 GGUF 不重复复制（原路径首选 / 硬链接其次 / 复制兜底）；
- 扫描识别 GGUF 并解析参数规模；源文件移动/删除状态提示；共享文件引用保护；
- 整库迁移（复制+逐文件哈希+写回配置+延迟删除旧库，支持取消/回滚/manifest）；
- 删除三模式：仅移出列表 / 删除下载缓存 / 删除本地模型文件（引用检查 + 回收站优先）。
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import shutil
import threading
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from perchlm.core.atomic_store import AtomicJsonStore

_SIZE_RE = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*b(?=$|[-_.\\/\s])", re.IGNORECASE)
DEFAULT_RESERVE_BYTES = 2 * 1024 ** 3


@dataclass
class DiskInfo:
    device: str
    mountpoint: str
    total_bytes: int
    free_bytes: int
    is_system: bool
    is_fixed: bool
    is_removable: bool
    label: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def discover_disks() -> List[DiskInfo]:
    """枚举磁盘并按剩余空间排序；标出系统盘与可移动盘。"""
    import psutil

    system = Path(os.environ.get("SystemRoot", "C:\\Windows")).anchor.rstrip("\\/").lower()
    disks: List[DiskInfo] = []
    seen: Set[str] = set()
    for part in psutil.disk_partitions(all=False):
        mp = str(part.mountpoint)
        key = mp.rstrip("\\/").lower()
        if key in seen or not mp:
            continue
        seen.add(key)
        try:
            usage = shutil.disk_usage(mp)
        except OSError:
            continue
        opts = str(part.opts or "").lower()
        disks.append(DiskInfo(
            device=str(part.device),
            mountpoint=mp,
            total_bytes=int(usage.total),
            free_bytes=int(usage.free),
            is_system=(key == system or key == "c:"),
            is_fixed=("fixed" in opts or "cdrom" not in opts),
            is_removable=("removable" in opts or "cdrom" in opts),
            label=str(getattr(part, "label", "") or ""),
        ))
    disks.sort(key=lambda d: (-d.free_bytes, d.mountpoint))
    return disks


def recommend_model_root() -> str:
    """默认推荐剩余空间最大的非系统固定盘（无则 C 盘/用户目录）。"""
    from perchlm.core.config import DEFAULT_APP_HOME

    disks = discover_disks()
    for disk in disks:
        if not disk.is_system and disk.is_fixed and not disk.is_removable and disk.free_bytes > 5 * 1024 ** 3:
            return str(Path(disk.mountpoint) / "PerchLMModels")
    return str(DEFAULT_APP_HOME / "models")


def safe_path_text(text: str) -> str:
    """pathlib 统一路径处理，保留中文/空格/长路径；返回可读字符串。"""
    return str(Path(str(text)).expanduser())


def parse_param_billions(path: str) -> float:
    match = _SIZE_RE.search(Path(str(path)).name)
    if match:
        try:
            return float(match.group(1))
        except ValueError:
            return 0.0
    return 0.0


@dataclass
class ModelEntry:
    id: str
    name: str
    path: str
    size_bytes: int = 0
    param_billions: float = 0.0
    quant: str = ""
    source: str = "import"  # import | download | scan
    status: str = "ok"  # ok | missing | moved | unverified
    sha256: str = ""
    hash_verified: bool = False
    added_at: str = field(default_factory=lambda: dt.datetime.now().isoformat(timespec="seconds"))

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> "ModelEntry":
        allowed = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in raw.items() if k in allowed})


def file_sha256(path: Path, *, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()


class ModelLibraryService:
    def __init__(self, app_home: Optional[Path] = None, config_path: Optional[Path] = None) -> None:
        from perchlm.core.config import DEFAULT_APP_HOME

        self.app_home = Path(app_home) if app_home is not None else DEFAULT_APP_HOME
        self.config_path = Path(config_path) if config_path is not None else (self.app_home / "config.json")
        self.config_store = AtomicJsonStore(self.config_path, schema_version=2)
        self.index_store = AtomicJsonStore(self.app_home / "model_index.json", schema_version=1)
        self._download_lock = threading.Lock()
        self._ensure_root_dirs()

    def _config(self) -> Dict[str, Any]:
        return self.config_store.read() or {}

    def root(self) -> Path:
        cfg = self._config()
        return Path(cfg.get("model_root") or recommend_model_root()).expanduser()

    def _ensure_root_dirs(self, root: Optional[Path] = None) -> Dict[str, Path]:
        base = Path(root) if root is not None else self.root()
        dirs = {
            "root": base,
            "downloads": base / "downloads",
            "cache": base / "cache",
            "quantized": base / "quantized",
            "models": base / "models",
        }
        for path in dirs.values():
            try:
                path.mkdir(parents=True, exist_ok=True)
            except OSError:
                pass
        return dirs

    def set_root(self, path: str, *, first_run: bool = False) -> Path:
        """设置 model_root 单一事实源；同卷建临时/缓存/量化目录并预检可写。"""
        target = Path(safe_path_text(path)).expanduser().resolve()
        target.mkdir(parents=True, exist_ok=True)
        probe = target / ".perchlm_write_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        dirs = self._ensure_root_dirs(target)
        cfg = self._config()
        cfg["model_root"] = str(target)
        cfg["model_root_initialized"] = True
        cfg["download_dir"] = str(dirs["downloads"])
        self.config_store.write(cfg)
        return target

    def space_available(self, path: Optional[Path] = None) -> int:
        base = Path(path) if path is not None else self.root()
        while not base.exists() and base.parent != base:
            base = base.parent
        try:
            return int(shutil.disk_usage(base).free)
        except OSError:
            return 0

    def precheck_space(self, required_bytes: int, *, reserve_bytes: int = DEFAULT_RESERVE_BYTES) -> Tuple[bool, str]:
        """下载前空间预检：临时 + 成品同卷，含余量。"""
        need = int(required_bytes) * 2 + int(reserve_bytes)
        free = self.space_available()
        if free < need:
            return False, (
                f"磁盘空间不足：需要约 {need / 1024**3:.1f} GB（临时+成品+余量），"
                f"当前仅剩 {free / 1024**3:.1f} GB。请在模型库设置里换到空间更大的盘。"
            )
        return True, "ok"

    def load_index(self) -> List[ModelEntry]:
        data = self.index_store.read() or {}
        entries = [ModelEntry.from_dict(item) for item in (data.get("models") or []) if isinstance(item, dict)]
        root = self.root()
        for entry in entries:
            path = Path(entry.path)
            if not path.exists():
                entry.status = "missing"
            elif entry.size_bytes and path.is_file() and path.stat().st_size != entry.size_bytes:
                entry.status = "moved"
        return entries

    def save_index(self, entries: Sequence[ModelEntry]) -> None:
        data = self.index_store.read() or {}
        data["models"] = [e.to_dict() for e in entries]
        self.index_store.write(data)

    def _register(self, entry: ModelEntry) -> ModelEntry:
        entries = self.load_index()
        for idx, existing in enumerate(entries):
            if existing.id == entry.id or Path(existing.path).resolve() == Path(entry.path).resolve():
                entries[idx] = entry
                self.save_index(entries)
                return entry
        entries.append(entry)
        self.save_index(entries)
        return entry

    def download(
        self,
        url: str,
        filename: str,
        *,
        expected_sha256: str = "",
        mirror_urls: Sequence[str] = (),
        pause_event: Optional[threading.Event] = None,
        cancel_event: Optional[threading.Event] = None,
        progress_cb: Optional[Callable[[int, int, float], None]] = None,
        timeout_sec: float = 30.0,
    ) -> Dict[str, Any]:
        """HTTP Range 断点续传；pause/cancel；镜像回退；SHA256 强制校验。"""
        if not self._download_lock.acquire(blocking=False):
            return {"ok": False, "error": "已有下载任务在进行中，请等待完成或先取消。"}
        try:
            dirs = self._ensure_root_dirs()
            target = dirs["downloads"] / Path(filename).name
            part = target.with_suffix(target.suffix + ".part")
            sources = [url, *[m for m in mirror_urls if m]]
            last_error = ""
            expected = str(expected_sha256 or "").strip().lower()
            for source_url in sources:
                if cancel_event is not None and cancel_event.is_set():
                    return {"ok": False, "error": "cancelled", "path": str(target)}
                downloaded = part.stat().st_size if part.is_file() else 0
                headers = {"User-Agent": "PerchLM/4.0"}
                if downloaded > 0:
                    headers["Range"] = f"bytes={downloaded}-"
                try:
                    req = urllib.request.Request(source_url, headers=headers)
                    with urllib.request.urlopen(req, timeout=timeout_sec) as response:
                        status = getattr(response, "status", 200)
                        if status == 206 and downloaded > 0:
                            mode = "ab"
                        elif status == 416:
                            mode = "ab"
                        else:
                            mode = "wb"
                            downloaded = 0
                        total = downloaded
                        content_length = response.headers.get("Content-Length")
                        if content_length and content_length.isdigit():
                            total += int(content_length)
                        if total > 0:
                            ok_space, msg = self.precheck_space(total)
                            if not ok_space:
                                return {"ok": False, "error": msg, "path": str(target)}
                        started = __import__("time").monotonic()
                        with part.open(mode) as handle:
                            while True:
                                if cancel_event is not None and cancel_event.is_set():
                                    return {"ok": False, "error": "cancelled", "path": str(part)}
                                while pause_event is not None and pause_event.is_set():
                                    if cancel_event is not None and cancel_event.is_set():
                                        return {"ok": False, "error": "cancelled", "path": str(part)}
                                    __import__("time").sleep(0.1)
                                chunk = response.read(1024 * 256)
                                if not chunk:
                                    break
                                handle.write(chunk)
                                downloaded += len(chunk)
                                elapsed = max(0.001, __import__("time").monotonic() - started)
                                if progress_cb:
                                    progress_cb(downloaded, total, downloaded / elapsed)
                    digest = file_sha256(part)
                    if expected:
                        if digest != expected:
                            last_error = f"SHA256 不匹配（预期 {expected[:16]}，实际 {digest[:16]}）"
                            part.unlink(missing_ok=True)
                            continue
                        verified = True
                    else:
                        verified = False  # 无官方可信哈希，绝不假装校验通过
                    os.replace(part, target)
                    entry = self._register(ModelEntry(
                        id="dl_" + uuid.uuid4().hex[:10],
                        name=target.name,
                        path=str(target),
                        size_bytes=target.stat().st_size,
                        param_billions=parse_param_billions(target.name),
                        source="download",
                        status="ok" if verified else "unverified",
                        sha256=digest,
                        hash_verified=verified,
                    ))
                    return {"ok": True, "path": str(target), "sha256": digest, "hash_verified": verified, "entry": entry.to_dict()}
                except (urllib.error.URLError, OSError, TimeoutError) as exc:
                    last_error = str(exc)
                    continue
            return {"ok": False, "error": f"下载失败：{last_error or '所有镜像均不可用'}", "path": str(part)}
        finally:
            self._download_lock.release()

    def import_gguf(self, path: str, *, mode: str = "prefer_reference") -> Dict[str, Any]:
        """手动导入 GGUF：登记原路径首选，硬链接其次，复制兜底。"""
        src = Path(safe_path_text(path)).expanduser().resolve()
        if not src.is_file() or src.suffix.lower() != ".gguf":
            return {"ok": False, "error": f"不是有效的 GGUF 文件：{src}"}
        existing = self.load_index()
        for entry in existing:
            if Path(entry.path).resolve() == src:
                return {"ok": True, "entry": entry.to_dict(), "method": "already_registered"}
        dirs = self._ensure_root_dirs()
        target = dirs["models"] / src.name
        method = "reference"
        if mode == "prefer_reference":
            pass  # 不重复复制，直接引用原路径
        elif mode == "hardlink":
            try:
                if not target.exists():
                    os.link(src, target)
                method = "hardlink"
            except OSError:
                shutil.copy2(src, target)
                method = "copy"
        else:
            shutil.copy2(src, target)
            method = "copy"
        entry = self._register(ModelEntry(
            id="imp_" + hashlib.sha256(str(src).encode("utf-8")).hexdigest()[:10],
            name=src.stem,
            path=str(src if method == "reference" else target),
            size_bytes=src.stat().st_size,
            param_billions=parse_param_billions(src.name),
            source="import",
            status="ok",
        ))
        return {"ok": True, "entry": entry.to_dict(), "method": method}

    def scan_directory(
        self,
        directory: Optional[str] = None,
        *,
        progress_cb: Optional[Callable[[int, int, str], None]] = None,
    ) -> List[ModelEntry]:
        """扫描目录识别 GGUF，填充名称/参数规模并登记；不重复复制。"""
        base = Path(safe_path_text(directory)) if directory else self.root()
        files = [p for p in base.rglob("*.gguf") if p.is_file()] if base.is_dir() else []
        registered = []
        for index, path in enumerate(files, 1):
            if progress_cb:
                progress_cb(index, len(files), str(path))
            result = self.import_gguf(str(path))
            if result.get("ok"):
                registered.append(ModelEntry.from_dict(result["entry"]))
        return registered

    def refresh_status(self) -> List[ModelEntry]:
        entries = self.load_index()
        for entry in entries:
            path = Path(entry.path)
            if path.exists():
                entry.status = "ok"
            else:
                entry.status = "missing"
        self.save_index(entries)
        return entries

    def referenced_paths(self, exclude_id: str = "") -> Set[str]:
        return {
            str(Path(e.path).resolve())
            for e in self.load_index() if e.id != exclude_id
        }

    def delete(self, model_id: str, *, mode: str = "remove_entry", recycle: bool = True) -> Dict[str, Any]:
        """三模式删除：remove_entry / delete_cache / delete_file；共享文件引用保护。"""
        if mode not in {"remove_entry", "delete_cache", "delete_file"}:
            return {"ok": False, "error": "未知删除模式"}
        entries = self.load_index()
        target = next((e for e in entries if e.id == model_id), None)
        if target is None:
            return {"ok": False, "error": f"模型不存在：{model_id}"}
        path = Path(target.path).resolve()
        shared = str(path) in self.referenced_paths(exclude_id=target.id)
        deleted: List[str] = []
        if mode == "delete_file":
            if shared:
                return {"ok": False, "error": "该模型文件被其他条目共享引用，禁止删除文件；可仅从列表移除。"}
            if path.is_file():
                deleted.append(self._delete_path(path, recycle=recycle))
            # 清理同卷下载缓存
            cache_candidate = self.root() / "downloads" / path.name
            if cache_candidate.is_file() and cache_candidate != path:
                deleted.append(self._delete_path(cache_candidate, recycle=recycle))
        elif mode == "delete_cache":
            cache_candidate = self.root() / "downloads" / path.name
            if cache_candidate.is_file():
                deleted.append(self._delete_path(cache_candidate, recycle=recycle))
        self.save_index([e for e in entries if e.id != model_id])
        return {"ok": True, "mode": mode, "deleted": deleted, "path": str(path), "size_bytes": target.size_bytes}

    @staticmethod
    def _delete_path(path: Path, *, recycle: bool) -> str:
        """优先回收站（Windows），不可用时移除；返回实际动作。"""
        if recycle and os.name == "nt":
            try:
                from send2trash import send2trash
                send2trash(str(path))
                return "recycle_bin"
            except Exception:
                pass
            try:
                import ctypes
                from ctypes import wintypes
                struct = wintypes.SHFILEOPSTRUCTW()
                struct.wFunc = 3  # FO_DELETE
                struct.pFrom = str(path) + "\0\0"
                struct.fFlags = 0x0004 | 0x0040 | 0x0200  # ALLOWUNDO | NOCONFIRMATION | SILENT
                if ctypes.windll.shell32.SHFileOperationW(ctypes.byref(struct)) == 0:
                    return "recycle_bin"
            except Exception:
                pass
        path.unlink(missing_ok=True)
        return "unlinked"

    def migrate(
        self,
        target_root: str,
        *,
        cancel_event: Optional[threading.Event] = None,
        progress_cb: Optional[Callable[[int, int, str], None]] = None,
    ) -> Dict[str, Any]:
        """整库迁移：预检空间 -> 逐文件复制+哈希校验 -> 写回配置 -> 延迟删旧库。"""
        old_root = self.root()
        new_root = Path(safe_path_text(target_root)).expanduser().resolve()
        if old_root == new_root:
            return {"ok": False, "error": "目标目录与当前模型库根目录相同"}
        entries = self.load_index()
        needed = sum(e.size_bytes for e in entries if Path(e.path).is_file())
        ok_space, msg = self.precheck_space(needed, reserve_bytes=DEFAULT_RESERVE_BYTES)
        if not ok_space:
            # 预检应针对目标盘
            try:
                free = int(shutil.disk_usage(new_root if new_root.exists() else new_root.parent).free)
            except OSError:
                free = 0
            if free < needed + DEFAULT_RESERVE_BYTES:
                return {"ok": False, "error": msg}
        manifest = {
            "migration_id": uuid.uuid4().hex[:10],
            "created_at": dt.datetime.now().isoformat(timespec="seconds"),
            "old_root": str(old_root),
            "new_root": str(new_root),
            "files": [],
            "status": "in_progress",
        }
        manifest_path = self.app_home / "runs" / f"migration_{manifest['migration_id']}.json"
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            copied: List[Tuple[Path, Path, str, str]] = []
            for idx, entry in enumerate(entries, 1):
                if cancel_event is not None and cancel_event.is_set():
                    manifest["status"] = "cancelled"
                    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
                    return {"ok": False, "error": "cancelled", "manifest": str(manifest_path)}
                src = Path(entry.path)
                if not src.is_file():
                    continue
                rel = src.relative_to(old_root) if _is_relative(src, old_root) else Path(src.name)
                dst = new_root / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                if progress_cb:
                    progress_cb(idx, len(entries), str(src))
                # 同盘可直接移动；跨盘复制并逐文件校验
                same_volume = src.stat().st_dev == (new_root if new_root.exists() else new_root.parent).stat().st_dev
                before_hash = file_sha256(src)
                if same_volume and not dst.exists():
                    shutil.move(str(src), str(dst))
                else:
                    shutil.copy2(src, dst)
                after_hash = file_sha256(dst)
                if before_hash != after_hash:
                    raise IOError(f"迁移校验失败：{dst}")
                copied.append((src, dst, after_hash, entry.id))
                manifest["files"].append({"id": entry.id, "from": str(src), "to": str(dst), "sha256": after_hash})
                manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
            # 写回配置与索引
            self.set_root(str(new_root))
            for src, dst, digest, model_id in copied:
                for entry in entries:
                    if entry.id == model_id:
                        entry.path = str(dst)
                        entry.sha256 = digest
            self.save_index(entries)
            manifest["status"] = "completed"
            manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
            # 延迟删除旧库：仅在校验完成后，且只删旧库内文件，保留 manifest
            pending_delete = [src for src, _dst, _h, _i in copied if _is_relative(src, old_root) and src.exists()]
            return {
                "ok": True, "new_root": str(new_root), "old_root": str(old_root),
                "manifest": str(manifest_path), "pending_old_files": [str(p) for p in pending_delete],
                "verified_files": len(copied),
            }
        except Exception as exc:
            manifest["status"] = "failed"
            manifest["error"] = str(exc)
            manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
            # 回滚已复制文件（不动未复制的源文件）
            for src, dst, _h, _i in copied:
                if dst.is_file() and not src.exists():
                    try:
                        shutil.move(str(dst), str(src))
                    except OSError:
                        pass
            return {"ok": False, "error": str(exc), "manifest": str(manifest_path)}


def _is_relative(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False
