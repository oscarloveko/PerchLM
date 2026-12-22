"""本地扩展服务层：把知识库/RAG、MCP、插件、多平台适配和更新器接到 PerchLM。

说明：主程序沿用现有的 ``~/.perchlm`` 便携数据目录，避免升级后丢失原有会话与模型；
多平台适配器以 portable 模式提供统一目录，模型路径仍由主配置控制。
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from extensions.kb.manager import KnowledgeBaseManager, RetrievalHit
from extensions.mcp.client import McpRegistry, McpServerConfig, McpToolSpec
from extensions.platform_adapter.hardware import (
    detect_cross_platform_accelerator,
    get_sandbox_advisory,
)
from extensions.platform_adapter.paths import resolve_platform_paths
from extensions.plugins.manager import PluginManager
from extensions.updater.updater import AutoUpdater
from perchlm.core.config import APP_VERSION, resource_root

DEFAULT_KB_ID = "default"


@dataclass
class McpServerRecord:
    server_id: str
    name: str
    transport: str = "stdio"
    command: List[str] = field(default_factory=list)
    url: str = ""
    env: Dict[str, str] = field(default_factory=dict)
    timeout_sec: float = 15.0

    def to_config(self) -> McpServerConfig:
        return McpServerConfig(
            server_id=self.server_id,
            name=self.name,
            transport=self.transport,
            command=list(self.command),
            url=self.url,
            env=dict(self.env),
            timeout_sec=self.timeout_sec,
        )


class ExtensionCenter:
    """七个扩展模块的宿主服务（供 UI 与聊天页共用）。"""

    def __init__(
        self,
        app_home: Optional[Path] = None,
        *,
        restore_plugins: bool = True,
        mcp_confirm_callback: Optional[Callable[[str, Dict[str, Any]], bool]] = None,
    ) -> None:
        if app_home is None:
            self.paths = resolve_platform_paths(use_portable_home=True).ensure_all()
            self.base_dir = self.paths.data_dir
            self.kb_dir = self.paths.kb_dir
            self.plugins_dir = self.paths.plugins_dir
            self.cache_dir = self.paths.cache_dir
            self.logs_dir = self.paths.logs_dir
        else:
            base = Path(app_home)
            self.base_dir = base
            self.kb_dir = base / "kb"
            self.plugins_dir = base / "plugins"
            self.cache_dir = base / "cache"
            self.logs_dir = base / "logs"
            for directory in (self.base_dir, self.kb_dir, self.plugins_dir, self.cache_dir, self.logs_dir):
                directory.mkdir(parents=True, exist_ok=True)
            self.paths = resolve_platform_paths(use_portable_home=True)

        self.kb = KnowledgeBaseManager(self.kb_dir / "kb.sqlite")
        # 当前内置没有加载本地 embedding 模型，明确标记为 BM25 降级而不是假装“混合检索”
        self.kb.state.degraded = True
        self.kb.state.status_text = "本地向量模型未加载，已降级为 BM25 关键词检索"
        self.plugins = PluginManager(self.plugins_dir)
        self.mcp = McpRegistry()
        self.mcp_confirm_callback = mcp_confirm_callback
        self.mcp_config_file = self.base_dir / "mcp_servers.json"
        self.update_settings_file = self.base_dir / "updater_settings.json"
        self.mcp_servers: List[McpServerRecord] = self._load_mcp_servers()
        if restore_plugins:
            self.plugins.restore_enabled_plugins()

    # ------------------------------------------------------------------ platform
    def platform_summary(self) -> Dict[str, Any]:
        accelerator = detect_cross_platform_accelerator()
        sandbox = get_sandbox_advisory()
        return {
            "base_dir": str(self.base_dir),
            "kb_db": str(self.kb_dir / "kb.sqlite"),
            "plugins_dir": str(self.plugins_dir),
            "accelerator": asdict(accelerator),
            "sandbox": sandbox,
        }

    # ------------------------------------------------------------------ knowledge base
    def import_kb_file(self, file_path: Path) -> Dict[str, object]:
        return self.kb.import_file(DEFAULT_KB_ID, Path(file_path))

    def delete_kb_file(self, file_path: Path) -> bool:
        return self.kb.delete_file(DEFAULT_KB_ID, Path(file_path))

    def rebuild_kb(self) -> Dict[str, int]:
        return self.kb.rebuild_index(DEFAULT_KB_ID)

    def kb_sources(self) -> List[str]:
        return self.kb.store.list_sources(DEFAULT_KB_ID)

    def kb_search(self, query: str, top_k: int = 4) -> List[RetrievalHit]:
        return self.kb.search(DEFAULT_KB_ID, query, top_k=top_k)

    @staticmethod
    def build_kb_context(hits: List[RetrievalHit], start_index: int = 1) -> str:
        """只返回本地知识库参考资料片段，编号可接在联网结果后面。"""
        if not hits:
            return ""
        lines = ["【本地知识库参考资料】"]
        for offset, hit in enumerate(hits):
            number = start_index + offset
            filename = Path(hit.chunk.source_path).name
            location = f"第 {hit.chunk.page} 页 · {hit.chunk.heading or '正文'}"
            lines.append(f"[{number}] 来源：{filename}（{location}）\n{hit.chunk.text}")
        lines.append(
            "以上为本地知识库资料，请优先依据资料回答，并在引用处标注对应编号；资料不足时明确说明，不要编造。"
        )
        return "\n\n".join(lines)

    # ------------------------------------------------------------------ MCP config store
    def _load_mcp_servers(self) -> List[McpServerRecord]:
        if not self.mcp_config_file.exists():
            return []
        try:
            raw = json.loads(self.mcp_config_file.read_text(encoding="utf-8"))
        except Exception:
            return []
        items = raw.get("servers", []) if isinstance(raw, dict) else []
        records: List[McpServerRecord] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            try:
                record = McpServerRecord(
                    server_id=str(item["server_id"]),
                    name=str(item.get("name") or item["server_id"]),
                    transport=str(item.get("transport") or "stdio"),
                    command=[str(x) for x in (item.get("command") or [])],
                    url=str(item.get("url") or ""),
                    env={str(k): str(v) for k, v in (item.get("env") or {}).items()},
                    timeout_sec=float(item.get("timeout_sec") or 15.0),
                )
            except Exception:
                continue
            if record.server_id and record.transport in ("stdio", "http"):
                records.append(record)
        return records

    def save_mcp_servers(self) -> None:
        payload = {
            "version": 1,
            "servers": [asdict(record) for record in self.mcp_servers],
        }
        self.mcp_config_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.mcp_config_file.with_name(self.mcp_config_file.name + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.mcp_config_file)

    def add_mcp_server(self, record: McpServerRecord) -> None:
        self.mcp_servers = [r for r in self.mcp_servers if r.server_id != record.server_id]
        self.mcp_servers.append(record)
        self.save_mcp_servers()

    def start_mcp_server(
        self,
        server_id: str,
        confirm_callback: Optional[Callable[[str, Dict[str, Any]], bool]] = None,
    ) -> List[McpToolSpec]:
        record = next((r for r in self.mcp_servers if r.server_id == server_id), None)
        if record is None:
            raise KeyError(f"未配置 MCP 服务器：{server_id}")
        callback = confirm_callback or self.mcp_confirm_callback
        return self.mcp.register_and_start(record.to_config(), confirm_callback=callback)

    def stop_mcp_server(self, server_id: str) -> bool:
        return self.mcp.stop(server_id)

    def stop_all_mcp(self) -> None:
        self.mcp.stop_all()

    # ------------------------------------------------------------------ examples / updater
    @staticmethod
    def example_plugin_dir() -> Path:
        return resource_root() / "plugins_examples" / "calculator"

    def load_updater_settings(self) -> Dict[str, str]:
        try:
            raw = json.loads(self.update_settings_file.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return {
                    "manifest_url": str(raw.get("manifest_url") or ""),
                    "verify_secret": str(raw.get("verify_secret") or ""),
                }
        except Exception:
            pass
        return {"manifest_url": "", "verify_secret": ""}

    def save_updater_settings(self, manifest_url: str, verify_secret: str) -> None:
        try:
            payload = {"version": 1, "manifest_url": manifest_url.strip(), "verify_secret": verify_secret}
            tmp = self.update_settings_file.with_name(self.update_settings_file.name + ".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.update_settings_file)
        except Exception:
            pass

    def make_updater(self, manifest_url: str, verify_secret: Optional[str] = None) -> AutoUpdater:
        """按需创建更新器；是否替换正在运行的 exe 由调用方明确决定。"""
        return AutoUpdater(APP_VERSION, manifest_url, verify_secret=verify_secret or None)

    def shutdown(self) -> None:
        try:
            self.mcp.stop_all()
        except Exception:
            pass
