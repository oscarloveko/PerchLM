"""线条图标：SVG 入仓（perchlm/ui/icons/*.svg），按状态替换颜色后渲染成 QIcon/QPixmap。

不在页面里用 emoji 当图标；颜色一律来自 theme token。
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Dict, Optional

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

from .theme import T

ICON_DIR = Path(__file__).resolve().parent / "icons"

_ALIASES: Dict[str, str] = {
    "market": "store",
    "library": "box",
    "quantize": "convert",
    "monitor": "activity",
    "extensions": "puzzle",
    "guide": "book",
    "settings": "sliders",
    "chat": "chat",
    "new": "plus",
    "search": "search",
    "send": "send",
    "close": "close",
    "file": "file",
    "folder": "folder",
    "copy": "copy",
    "refresh": "refresh",
    "download": "download",
    "check": "check",
    "warn": "alert",
    "error": "alert",
    "more": "more",
    "play": "play",
    "stop": "stop",
    "trash": "trash",
    "star": "star",
    "spark": "spark",
    "chevron": "chevron",
}


def _svg_text(name: str, color: str) -> Optional[str]:
    key = _ALIASES.get(name, name)
    path = ICON_DIR / f"{key}.svg"
    if not path.is_file():
        return None
    return path.read_text(encoding="utf-8").replace("currentColor", color)


@lru_cache(maxsize=256)
def pixmap(name: str, color: str = T.text2, size: int = 18) -> Optional[QPixmap]:
    text = _svg_text(name, color)
    if text is None:
        return None
    renderer = QSvgRenderer(QByteArray(text.encode("utf-8")))
    if not renderer.isValid():
        return None
    ratio = 2
    pm = QPixmap(size * ratio, size * ratio)
    pm.setDevicePixelRatio(ratio)
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    renderer.render(painter, QRectF(0, 0, size, size))
    painter.end()
    return pm


def icon(name: str, color: str = T.text2, size: int = 18) -> QIcon:
    pm = pixmap(name, color, size)
    return QIcon(pm) if pm is not None else QIcon()


def set_button_icon(button, name: str, color: str = T.text2, size: int = 16) -> None:
    """给已有按钮挂线条图标（不改变原文字/信号）。"""
    ic = icon(name, color, size)
    if not ic.isNull():
        button.setIcon(ic)
        button.setIconSize(pm_size(size))


def app_icon() -> QIcon:
    """应用图标（品牌 ico 文件，随 exe 嵌入，唯一出处）。"""
    from perchlm.core.config import resource_root

    path = resource_root() / "PerchLM.ico"
    return QIcon(str(path)) if path.is_file() else QIcon()


@lru_cache(maxsize=16)
def app_pixmap(size: int = 32) -> Optional[QPixmap]:
    ic = app_icon()
    if ic.isNull():
        return None
    return ic.pixmap(size, size)


def pm_size(size: int):
    from PySide6.QtCore import QSize

    return QSize(size, size)
