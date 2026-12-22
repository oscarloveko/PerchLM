"""PerchLM 持久化配置管理（本地 JSON 存储，零云端同步）。"""

from __future__ import annotations

import json
import secrets
import shutil
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, List, Optional


APP_VERSION = "4.2.2"
DEFAULT_APP_HOME = Path.home() / ".perchlm"
LEGACY_APP_HOME = Path.home() / ".localaibox"
DEFAULT_API_KEY = "perchlm-local-key"


def migrate_legacy_home(
    old_home: Optional[Path] = None,
    new_home: Optional[Path] = None,
) -> bool:
    """把旧版 LocalAIBox 的本地数据搬到 PerchLM 目录。

    旧路径仅用于一次性数据迁移：
    - 旧目录整体移动到 ``~/.perchlm``（同盘移动，不复制大模型）；
    - 如果新目录已经存在，先把新目录改名成 ``~/.perchlm.pre_migrate`` 备份；
    - 递归改写 JSON 里的绝对路径（config.json、model_index.json 等）。
    """
    old = Path(old_home) if old_home is not None else LEGACY_APP_HOME
    new = Path(new_home) if new_home is not None else DEFAULT_APP_HOME
    if old == new or not old.exists() or (new / ".legacy_migrated").exists():
        return False

    # 新目录可能由测试/首次启动提前创建过。旧数据是升级的唯一来源，
    # 先把新目录挪成备份，再把旧目录整体搬到新位置，避免覆盖丢失。
    if new.exists():
        backup = new.with_name(f"{new.name}.pre_migrate")
        if backup.exists():
            backup = new.with_name(f"{new.name}.pre_migrate_{int(time.time())}")
        try:
            shutil.move(str(new), str(backup))
        except Exception:
            return False

    try:
        shutil.move(str(old), str(new))
    except Exception:
        try:
            shutil.copytree(old, new, dirs_exist_ok=True)
        except Exception:
            return False

    old_text = str(old)
    new_text = str(new)
    old_posix = old.as_posix()
    new_posix = new.as_posix()

    def replace_value(value):
        if isinstance(value, str):
            return (
                value.replace(old_text, new_text)
                .replace(old_posix, new_posix)
            )
        if isinstance(value, list):
            return [replace_value(item) for item in value]
        if isinstance(value, dict):
            return {key: replace_value(item) for key, item in value.items()}
        return value

    for path in new.rglob("*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            updated = replace_value(data)
            if updated != data:
                path.write_text(
                    json.dumps(updated, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
        except Exception:
            continue
    try:
        (new / ".legacy_migrated").write_text("1", encoding="utf-8")
    except Exception:
        pass
    return True


def new_api_key() -> str:
    """每台机器随机生成的本地 llama-server / OpenAI 兼容接口密钥。"""
    return secrets.token_urlsafe(24)


def resource_root() -> Path:
    """Return the root that hosts bundled resources (vendor binaries etc.).

    In a PyInstaller one-file EXE the bundled files live in ``sys._MEIPASS``;
    during development they live in the project root.
    """
    if getattr(sys, "frozen", False):
        mei = getattr(sys, "_MEIPASS", None)
        if mei:
            return Path(mei)
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def resolve_backend_path(value: str) -> Path:
    """Resolve a configured backend path, including bundled vendor binaries.

    Relative paths are looked up in the bundled resources, next to the EXE,
    in the current working directory, and finally on ``PATH``.  This keeps
    the shipped EXE usable no matter which directory the user double-clicks
    it from, while still honoring an explicit absolute path from settings.
    """
    text = (value or "").strip()
    if not text:
        return Path("")
    p = Path(text).expanduser()
    if p.is_absolute():
        return p

    search_roots = [resource_root()]
    if getattr(sys, "frozen", False):
        search_roots.append(Path(sys.executable).resolve().parent)
    search_roots.append(Path.cwd())
    for base in search_roots:
        candidate = base / p
        if candidate.exists():
            return candidate

    found = shutil.which(text)
    if found:
        return Path(found)
    return resource_root() / p


@dataclass
class AppConfig:
    # 下载设置
    download_dir: str = str(DEFAULT_APP_HOME / "models")
    # 模型库单一事实源（v4.0.0）：空串表示尚未引导选择，由 ModelLibraryService 推荐大盘
    model_root: str = ""
    model_root_initialized: bool = False
    schema_version: int = 2
    max_concurrent_downloads: int = 2
    chunks_per_download: int = 4
    chunk_size_mb: int = 4

    # 分源代理设置（4.7）
    global_proxy_enabled: bool = False
    global_proxy_url: str = ""
    hf_proxy_url: str = ""
    modelscope_direct: bool = True

    # 后端设置
    llama_server_path: str = "vendor/llama-server.exe"
    llama_quantize_path: str = "vendor/llama-quantize.exe"
    ollama_path: str = "ollama"
    vllm_path: str = "vllm"
    custom_backend_path: str = ""
    default_host: str = "127.0.0.1"
    default_port: int = 11435
    api_key: str = field(default_factory=new_api_key)

    # 可选的强模型分类兜底（默认关闭；开启后只转发分类请求，回答仍由本地模型生成）
    strong_classifier_enabled: bool = False
    strong_classifier_base_url: str = ""
    strong_classifier_api_key: str = ""
    strong_classifier_model: str = ""

    # 可选的 SearXNG 兼容 JSON 搜索接口（留空则使用内置 360/百度/Bing 多引擎兜底抓取）
    search_api_url: str = ""
    search_api_key: str = ""
    # 搜索缓存 TTL（分钟，0=不缓存）与域名策略（每项一条；allowed 为空=不限制）
    search_cache_ttl_minutes: int = 30
    search_allowed_domains: List[str] = field(default_factory=list)
    search_blocked_domains: List[str] = field(default_factory=list)

    # 运行时守护（P1-2）：进程异常退出自动重启上限
    watchdog_enabled: bool = True
    watchdog_max_restarts: int = 3
    # 主模型启动失败时按顺序尝试的备用本地模型（只接受本机已存在文件，不自动下载）
    fallback_model_paths: List[str] = field(default_factory=list)
    # Ollama 服务地址（用于能力/模型发现；聊天可把接口设为 <地址>/v1）
    ollama_base_url: str = "http://127.0.0.1:11434"
    # 工作区 Python 脚本的静态安全检查（拒绝子进程/网络/eval 等危险调用）
    workspace_python_scan: bool = True
    # 智能体执行方式：auto=按模型/任务自动路由，free=自由工具循环，guided=小模型项目分步引导
    agent_execution_mode: str = "auto"

    # 界面设置
    theme: str = "dark"
    font_size: int = 13
    advanced_mode: bool = False
    # 上次使用的本地模型文件路径（重启后模型选择器恢复到它）
    last_model_path: str = ""

    # 日志与更新设置
    log_dir: str = str(DEFAULT_APP_HOME / "logs")
    log_retention_count: int = 500

    # 自定义模型源与提示词模板
    custom_sources: List[Dict[str, str]] = field(default_factory=list)
    custom_prompt_templates: Dict[str, str] = field(default_factory=dict)

    @classmethod
    def config_path(cls) -> Path:
        return DEFAULT_APP_HOME / "config.json"

    @classmethod
    def _store(cls, path: Optional[Path] = None) -> Any:
        from perchlm.core.atomic_store import AtomicJsonStore

        return AtomicJsonStore(
            path or cls.config_path(),
            schema_version=2,
            migrator=lambda d: {
                **d,
                "model_root": d.get("model_root") or "",
                "model_root_initialized": bool(d.get("model_root_initialized", False)),
                "schema_version": 2,
            },
        )

    @classmethod
    def load(cls) -> "AppConfig":
        p = cls.config_path()
        if not p.exists():
            cfg = cls()
            cfg.save()
            return cfg
        try:
            raw = cls._store(p).read()
            valid_fields = {f for f in cls.__dataclass_fields__}
            filtered = {k: v for k, v in raw.items() if k in valid_fields}
            cfg = cls(**filtered)
            # 旧版本默认使用公开的静态 key；升级后自动轮换为每机随机 key，
            # 同时保留用户自己设置过的自定义 key。
            if not cfg.api_key or cfg.api_key == DEFAULT_API_KEY or not raw.get("api_key"):
                cfg.api_key = new_api_key()
                try:
                    cfg.save()
                except Exception:
                    pass
            return cfg
        except Exception:
            return cls()

    def save(self) -> None:
        p = self.config_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        try:
            Path(self.download_dir).mkdir(parents=True, exist_ok=True)
            Path(self.log_dir).mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        payload = asdict(self)
        payload["schema_version"] = 2
        self._store(p).write(payload)
