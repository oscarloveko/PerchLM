"""模块 3：插件生态 — Manifest 校验、权限隔离、签名验证、热插拔生命周期与异常隔离。"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import shutil
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set

from extensions.common import CapabilityState, ErrorCode


SUPPORTED_PLUGIN_API_VERSION = "1.0"
VALID_PERMISSIONS = {"network", "filesystem", "model", "ui"}
_PLUGIN_ID_RE = re.compile(r"^[a-z0-9_]{1,64}$")
_MAX_PLUGIN_ZIP_BYTES = 200 * 1024 * 1024


def _safe_extract_zip(zip_path: Path, dest_dir: Path) -> None:
    """安全解压插件 ZIP：拒绝绝对路径、路径穿越、Zip Slip 和超大数据。"""
    dest_root = dest_dir.resolve()
    with zipfile.ZipFile(zip_path, "r") as zf:
        total = sum(int(info.file_size) for info in zf.infolist())
        if total > _MAX_PLUGIN_ZIP_BYTES:
            raise ValueError("插件压缩包解压后过大（上限 200 MB），已拒绝安装")
        for info in zf.infolist():
            name = info.filename.replace("\\", "/")
            parts = [p for p in name.split("/") if p]
            if not name or name.startswith("/") or ".." in parts or ":" in name.split("/")[0]:
                raise ValueError("插件压缩包包含不安全路径，已拒绝安装")
            target = (dest_dir / name).resolve()
            if target != dest_root and dest_root not in target.parents:
                raise ValueError("插件压缩包包含路径越界内容，已拒绝安装")
        zf.extractall(dest_dir)


@dataclass
class PluginManifest:
    id: str
    name: str
    version: str
    api_version: str
    entry: str
    permissions: List[str] = field(default_factory=list)
    tools: List[Dict[str, Any]] = field(default_factory=list)
    min_app_version: str = "1.0.0"
    signature_sha256: Optional[str] = None


class PermissionDeniedError(PermissionError):
    """插件越权调用未声明权限的能力时抛出。"""


class PluginContext:
    """注入给插件 `register(ctx)` 的受控上下文对象。"""

    def __init__(
        self,
        plugin_id: str,
        declared_permissions: Set[str],
        manager: "PluginManager",
    ) -> None:
        self.plugin_id = plugin_id
        self.declared_permissions = declared_permissions
        self._manager = manager
        self.registered_tools: Dict[str, tuple[Dict[str, Any], Callable[..., Any]]] = {}
        self.prompt_templates: Dict[str, str] = {}

    def require_permission(self, perm: str) -> None:
        if perm not in self.declared_permissions:
            self._manager.state.record(
                "ERROR",
                ErrorCode.PLUGIN_PERMISSION_DENIED,
                f"插件 {self.plugin_id} 尝试越权访问 {perm}，已拒绝。",
            )
            raise PermissionDeniedError(f"插件「{self.plugin_id}」未声明「{perm}」权限，拒绝执行。")

    def register_tool(
        self,
        name: str,
        schema: Dict[str, Any],
        handler: Callable[[Dict[str, Any]], Any],
        *,
        required_permission: Optional[str] = None,
    ) -> None:
        def _wrapped(args: Dict[str, Any]) -> Any:
            if required_permission:
                self.require_permission(required_permission)
            return handler(args)

        self.registered_tools[name] = (schema, _wrapped)

    def register_prompt_template(self, title: str, content: str) -> None:
        self.prompt_templates[title] = content

    def get_model_client(self) -> Any:
        self.require_permission("model")
        return self._manager.model_client_factory() if self._manager.model_client_factory else None

    def log(self, message: str) -> None:
        self._manager.state.record("INFO", ErrorCode.OK, f"[plugin:{self.plugin_id}] {message}")


@dataclass
class LoadedPlugin:
    manifest: PluginManifest
    plugin_dir: Path
    enabled: bool = False
    context: Optional[PluginContext] = None
    last_error: str = ""


class PluginManager:
    """本地插件管理器：支持目录/ZIP 安装、权限确认、api_version 校验、签名校验与故障隔离。"""

    def __init__(
        self,
        plugins_dir: Path,
        *,
        require_signature: bool = False,
        model_client_factory: Optional[Callable[[], Any]] = None,
        state_file: Optional[Path] = None,
    ) -> None:
        self.plugins_dir = Path(plugins_dir)
        self.plugins_dir.mkdir(parents=True, exist_ok=True)
        self.require_signature = require_signature
        self.model_client_factory = model_client_factory
        self.state_file = Path(state_file) if state_file else (self.plugins_dir / "_plugin_state.json")
        self.state = CapabilityState(name="plugins")
        self.plugins: Dict[str, LoadedPlugin] = {}
        self._enabled_ids: Set[str] = self._read_enabled_state()
        self.discover_installed()

    @staticmethod
    def compute_entry_sha256(entry_file: Path) -> str:
        return hashlib.sha256(entry_file.read_bytes()).hexdigest()

    # ------------------------------------------------------------------ persistence
    def _read_enabled_state(self) -> Set[str]:
        if not self.state_file.exists():
            return set()
        try:
            raw = json.loads(self.state_file.read_text(encoding="utf-8"))
            raw_ids = raw.get("enabled", []) if isinstance(raw, dict) else []
            return {str(pid) for pid in raw_ids if isinstance(pid, str)}
        except Exception:
            return set()

    def _save_enabled_state(self, persist: bool = True) -> None:
        if not persist:
            return
        payload = {
            "version": 1,
            "enabled": sorted(pid for pid, lp in self.plugins.items() if lp.enabled),
        }
        try:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_file.with_name(self.state_file.name + ".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.state_file)
        except OSError:
            pass

    def discover_installed(self) -> None:
        """启动时扫描已安装插件目录（只读 manifest，不执行插件代码）。"""
        for child in self.plugins_dir.iterdir():
            if not child.is_dir() or child.name.startswith("_"):
                continue
            manifest_file = child / "manifest.json"
            if not manifest_file.exists():
                continue
            try:
                manifest, _entry = self._load_manifest(child, verify_signature=self.require_signature)
            except Exception as exc:
                self.state.record(
                    "WARN",
                    ErrorCode.PLUGIN_RUNTIME_ERROR,
                    f"已安装插件 {child.name} 校验失败，已忽略：{exc}",
                )
                continue
            self.plugins[manifest.id] = LoadedPlugin(manifest=manifest, plugin_dir=child, enabled=False)

    def restore_enabled_plugins(self) -> None:
        """按上次保存的启用状态重新加载插件（由宿主在启动后显式调用）。"""
        for pid in sorted(self._enabled_ids):
            if pid in self.plugins:
                self.enable(pid, persist=False)
        self._save_enabled_state()

    # ------------------------------------------------------------------ manifest
    def _load_manifest(self, src_dir: Path, *, verify_signature: bool) -> tuple[PluginManifest, Path]:
        manifest_file = src_dir / "manifest.json"
        if not manifest_file.exists():
            raise ValueError("插件缺少 manifest.json")
        raw = json.loads(manifest_file.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("manifest.json 格式错误")
        plugin_id = str(raw.get("id", ""))
        if not _PLUGIN_ID_RE.fullmatch(plugin_id) or plugin_id.startswith("_"):
            raise ValueError("插件 id 非法（仅允许小写字母、数字、下划线）")
        entry_text = str(raw.get("entry", "main.py"))
        if not entry_text or Path(entry_text).is_absolute():
            raise ValueError("插件入口路径非法")
        src_root = src_dir.resolve()
        entry_file = (src_dir / entry_text).resolve()
        if src_root not in entry_file.parents:
            raise ValueError("插件入口路径越界，已拒绝加载")
        if not entry_file.is_file():
            raise FileNotFoundError(f"插件入口文件不存在：{entry_text}")
        permissions = raw.get("permissions", [])
        if not isinstance(permissions, list):
            raise ValueError("插件权限声明必须是列表")
        manifest = PluginManifest(
            id=plugin_id,
            name=str(raw.get("name") or plugin_id),
            version=str(raw.get("version") or "0.0.0"),
            api_version=str(raw.get("api_version") or ""),
            entry=entry_text,
            permissions=[str(p) for p in permissions],
            tools=list(raw.get("tools", []) or []),
            min_app_version=str(raw.get("min_app_version", "1.0.0")),
            signature_sha256=raw.get("signature_sha256"),
        )
        if manifest.api_version != SUPPORTED_PLUGIN_API_VERSION:
            self.state.record("ERROR", ErrorCode.PLUGIN_API_MISMATCH, f"API 版本不兼容：{manifest.api_version}")
            raise ValueError(
                f"插件 API 版本（{manifest.api_version}）与当前宿主（{SUPPORTED_PLUGIN_API_VERSION}）不兼容，已拒绝安装。"
            )
        unknown_perms = set(manifest.permissions) - VALID_PERMISSIONS
        if unknown_perms:
            raise ValueError(f"插件声明了未定义权限：{unknown_perms}")
        if verify_signature or manifest.signature_sha256:
            actual_sig = self.compute_entry_sha256(entry_file)
            if not manifest.signature_sha256 or actual_sig.lower() != str(manifest.signature_sha256).lower():
                self.state.record("ERROR", ErrorCode.PLUGIN_SIGNATURE_INVALID, f"插件 {manifest.id} 签名校验失败")
                raise ValueError("插件签名校验失败，拒绝安装！")
        return manifest, entry_file

    # ------------------------------------------------------------------ lifecycle
    def install(
        self,
        source_path: Path,
        *,
        confirm_permissions: Optional[Callable[[PluginManifest], bool]] = None,
    ) -> PluginManifest:
        src = Path(source_path)
        staging_dir: Optional[Path] = None
        if src.is_file() and src.suffix.lower() == ".zip":
            staging_dir = self.plugins_dir / f"_tmp_{src.stem}"
            if staging_dir.exists():
                shutil.rmtree(staging_dir)
            staging_dir.mkdir(parents=True, exist_ok=True)
            try:
                _safe_extract_zip(src, staging_dir)
            except Exception:
                shutil.rmtree(staging_dir, ignore_errors=True)
                raise
            src_dir = staging_dir
        elif src.is_dir():
            src_dir = src
        else:
            raise ValueError(f"仅支持插件目录或 .zip 包：{src}")

        try:
            manifest, _entry = self._load_manifest(src_dir, verify_signature=self.require_signature)
            if confirm_permissions and not confirm_permissions(manifest):
                raise PermissionDeniedError("用户拒绝了插件权限请求，安装取消。")

            target_dir = self.plugins_dir / manifest.id
            if target_dir.exists():
                shutil.rmtree(target_dir)
            shutil.copytree(src_dir, target_dir)
            self._enabled_ids.discard(manifest.id)
            self.plugins[manifest.id] = LoadedPlugin(manifest=manifest, plugin_dir=target_dir, enabled=False)
            self._save_enabled_state()
            self.state.record("INFO", ErrorCode.OK, f"插件 {manifest.id} v{manifest.version} 安装成功")
            return manifest
        finally:
            if staging_dir and staging_dir.exists():
                shutil.rmtree(staging_dir, ignore_errors=True)

    def enable(self, plugin_id: str, *, persist: bool = True) -> bool:
        """加载并启用插件；若插件抛错则仅禁用该插件，隔离保护主程序。"""
        lp = self.plugins.get(plugin_id)
        if not lp:
            return False
        entry_file = lp.plugin_dir / lp.manifest.entry
        ctx = PluginContext(plugin_id, set(lp.manifest.permissions), self)
        try:
            spec = importlib.util.spec_from_file_location(f"perchlm_plugin_{plugin_id}", str(entry_file))
            if not spec or not spec.loader:
                raise ImportError("无法创建插件模块加载器")
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            if not hasattr(mod, "register"):
                raise AttributeError("插件入口缺少 register(ctx) 函数")
            mod.register(ctx)
            lp.context = ctx
            lp.enabled = True
            lp.last_error = ""
            self._enabled_ids.add(plugin_id)
            if persist:
                self._save_enabled_state()
            return True
        except Exception as exc:
            lp.enabled = False
            lp.context = None
            lp.last_error = str(exc)
            self._enabled_ids.discard(plugin_id)
            if persist:
                self._save_enabled_state()
            self.state.record("ERROR", ErrorCode.PLUGIN_RUNTIME_ERROR, f"插件 {plugin_id} 加载异常已自动禁用：{exc}")
            return False

    def disable(self, plugin_id: str, *, persist: bool = True) -> None:
        lp = self.plugins.get(plugin_id)
        if lp:
            lp.enabled = False
            lp.context = None
            self._enabled_ids.discard(plugin_id)
            if persist:
                self._save_enabled_state()

    def uninstall(self, plugin_id: str) -> bool:
        lp = self.plugins.pop(plugin_id, None)
        self._enabled_ids.discard(plugin_id)
        if not lp:
            self._save_enabled_state()
            return False
        lp.enabled = False
        lp.context = None
        if lp.plugin_dir.exists():
            shutil.rmtree(lp.plugin_dir, ignore_errors=True)
        self._save_enabled_state()
        return True

    def call_plugin_tool(self, tool_name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        for pid, lp in self.plugins.items():
            if not lp.enabled or not lp.context:
                continue
            if tool_name in lp.context.registered_tools:
                _, handler = lp.context.registered_tools[tool_name]
                try:
                    return {"ok": True, "plugin_id": pid, "result": handler(arguments)}
                except PermissionDeniedError as exc:
                    return {"ok": False, "code": ErrorCode.PLUGIN_PERMISSION_DENIED.value, "error": str(exc)}
                except Exception as exc:
                    lp.enabled = False
                    lp.last_error = str(exc)
                    self._enabled_ids.discard(pid)
                    self._save_enabled_state()
                    self.state.record("ERROR", ErrorCode.PLUGIN_RUNTIME_ERROR, f"插件 {pid} 运行时崩溃已禁用：{exc}")
                    return {"ok": False, "code": ErrorCode.PLUGIN_RUNTIME_ERROR.value, "error": str(exc)}
        return {"ok": False, "error": f"未找到已启用的插件工具：{tool_name}"}
