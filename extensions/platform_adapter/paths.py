"""模块 4：多平台适配层 — 路径规范（Windows / macOS / Linux）。"""

from __future__ import annotations

import os
import platform
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


@dataclass(frozen=True)
class PlatformPaths:
    os_type: str
    config_dir: Path
    data_dir: Path
    cache_dir: Path
    logs_dir: Path
    kb_dir: Path
    plugins_dir: Path
    models_dir: Path

    def ensure_all(self) -> "PlatformPaths":
        for d in (
            self.config_dir,
            self.data_dir,
            self.cache_dir,
            self.logs_dir,
            self.kb_dir,
            self.plugins_dir,
            self.models_dir,
        ):
            d.mkdir(parents=True, exist_ok=True)
        return self


def resolve_platform_paths(
    *,
    system_override: Optional[str] = None,
    home_override: Optional[Path] = None,
    use_portable_home: bool = False,
) -> PlatformPaths:
    """按系统规范解析配置/数据/缓存目录；支持 portable 模式统一落盘至 ~/.perchlm/。"""
    sys_name = (system_override or platform.system()).lower()
    home = Path(home_override) if home_override else Path.home()

    if use_portable_home:
        base = home / ".perchlm"
        return PlatformPaths(
            os_type=sys_name,
            config_dir=base / "config",
            data_dir=base,
            cache_dir=base / "cache",
            logs_dir=base / "logs",
            kb_dir=base / "kb",
            plugins_dir=base / "plugins",
            models_dir=base / "models",
        )

    if sys_name.startswith("win"):
        if home_override is not None:
            appdata = home / "AppData" / "Roaming" / "PerchLM"
            local_app = home / "AppData" / "Local" / "PerchLM"
        else:
            appdata = Path(os.environ.get("APPDATA", str(home / "AppData" / "Roaming"))) / "PerchLM"
            local_app = Path(os.environ.get("LOCALAPPDATA", str(home / "AppData" / "Local"))) / "PerchLM"
        return PlatformPaths(
            os_type="windows",
            config_dir=appdata / "config",
            data_dir=appdata,
            cache_dir=local_app / "cache",
            logs_dir=local_app / "logs",
            kb_dir=appdata / "kb",
            plugins_dir=appdata / "plugins",
            models_dir=local_app / "models",
        )

    if sys_name == "darwin":
        app_sup = home / "Library" / "Application Support" / "PerchLM"
        caches = home / "Library" / "Caches" / "PerchLM"
        logs = home / "Library" / "Logs" / "PerchLM"
        return PlatformPaths(
            os_type="macos",
            config_dir=app_sup / "config",
            data_dir=app_sup,
            cache_dir=caches,
            logs_dir=logs,
            kb_dir=app_sup / "kb",
            plugins_dir=app_sup / "plugins",
            models_dir=app_sup / "models",
        )

    # Linux (XDG Base Directory)；显式传 home_override 时按它计算，保证测试/沙箱可预测
    if home_override is not None:
        cfg = home / ".config" / "perchlm"
        data = home / ".local" / "share" / "perchlm"
        cache = home / ".cache" / "perchlm"
    else:
        cfg = Path(os.environ.get("XDG_CONFIG_HOME", str(home / ".config"))) / "perchlm"
        data = Path(os.environ.get("XDG_DATA_HOME", str(home / ".local" / "share"))) / "perchlm"
        cache = Path(os.environ.get("XDG_CACHE_HOME", str(home / ".cache"))) / "perchlm"
    return PlatformPaths(
        os_type="linux",
        config_dir=cfg,
        data_dir=data,
        cache_dir=cache,
        logs_dir=data / "logs",
        kb_dir=data / "kb",
        plugins_dir=data / "plugins",
        models_dir=data / "models",
    )
