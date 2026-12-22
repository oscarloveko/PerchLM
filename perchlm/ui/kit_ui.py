"""Kit 适配层（桥接，不是第二套主题）。

页面只需要 `label / Card / Badge / button / chip / PageHeader / EmptyState` 这几个轻量入口；
本模块把它们全部落到 UI Kit 的 token（`theme.T`）与 Kit 组件（`components.py`）上：

- 文字：旧 kind 名映射到 Kit QSS 里真实存在的 objectName
  （`SectionLabel -> SectionTitle`、`Hint -> Faint`、`PageSub/CardSub -> Muted` …）；
- 按钮：`primary -> #Primary`、`ghost -> #Ghost`、`chip -> #Chip`，其余走 Kit 默认按钮；
- 图标：统一走 `icons_pkg`（SVG 入仓），颜色取 Kit token；
- 卡片/页眉/空状态：用 Kit 的 `card()` / `label()` 搭建，不写第二套 QSS。

约束：`perchlm/ui/theme.py`、`perchlm/ui/components.py` 是 Kit 原样落库，本模块**不许**改它们，
也不许在这里新增视觉数值。Kit 里已有专门组件的地方（`ModelCard` / `PluginRow` / `SwitchRow` /
`StepBar` / `FileResultCard` / `FailureCard` / `ExampleCard` / `Composer` / `InspectorDrawer`）
应当直接在页面里用，不要再经这一层。
"""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QFontMetrics
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from . import icons_pkg
from .components import btn as kit_btn
from .components import label as kit_label
from .theme import T

#: 页面内容区统一内边距（左, 上, 右, 下）
PAGE_MARGINS = (24, 18, 24, 18)

#: 旧 kind → Kit objectName（键必须在 Kit qss 里有真实样式）
_KINDS = {
    "PageTitle": "PageTitle",
    "CardTitle": "CardTitle",
    "SectionLabel": "SectionTitle",
    "SectionTitle": "SectionTitle",
    "PageSub": "Muted",
    "CardSub": "Muted",
    "Hint": "Faint",
    "Muted": "Muted",
    "Faint": "Faint",
    "Body": "Body",
    "Value": "Body",
    "AccentText": "AccentText",
    "WarnText": "WarnText",
}


def page_margins() -> tuple:
    return PAGE_MARGINS


# ---------------------------------------------------------------- 文本
def label(text: str = "", *, kind: str = "Muted", wrap: bool = False) -> QLabel:
    """kind: PageTitle / PageSub / CardTitle / CardSub / SectionLabel / Muted / Hint / Value。"""
    return kit_label(text, _KINDS.get(kind, "Muted"), wrap)


# ---------------------------------------------------------------- 卡片
class Card(QFrame):
    """Kit `QFrame#Card` + 可选标题/副标题 + 内容区。"""

    def __init__(self, title: str = "", subtitle: str = "", *, parent: Optional[QWidget] = None,
                 object_name: str = "Card", padding: int = 16) -> None:
        super().__init__(parent)
        self.setObjectName("Panel" if object_name in ("Panel", "SoftCard") else "Card")
        self._root = QVBoxLayout(self)
        self._root.setContentsMargins(padding, padding, padding, padding)
        self._root.setSpacing(10)
        self.header: Optional[QWidget] = None
        self.body = QVBoxLayout()
        self.body.setContentsMargins(0, 0, 0, 0)
        self.body.setSpacing(8)
        if title:
            self.header = QWidget()
            hl = QVBoxLayout(self.header)
            hl.setContentsMargins(0, 0, 0, 0)
            hl.setSpacing(2)
            hl.addWidget(label(title, kind="CardTitle"))
            if subtitle:
                hl.addWidget(label(subtitle, kind="CardSub", wrap=True))
            self._root.addWidget(self.header)
        self._root.addLayout(self.body)

    def add(self, widget: QWidget) -> None:
        self.body.addWidget(widget)

    def add_layout(self, layout) -> None:
        self.body.addLayout(layout)

    def add_stretch(self) -> None:
        self.body.addStretch(1)


# ---------------------------------------------------------------- 徽章
_BADGE = {
    "ok": (T.accent, T.accent_soft),
    "accent": (T.accent, T.accent_soft),
    "warn": (T.warn, "rgba(217,164,65,0.12)"),
    "err": (T.danger, "rgba(217,138,122,0.14)"),
    "neutral": (T.text2, T.raised),
    "muted": (T.text3, "rgba(255,255,255,0.04)"),
}


class Badge(QLabel):
    """状态徽章：ok / warn / err / neutral / muted（颜色全部取 Kit token）。"""

    def __init__(self, text: str = "", variant: str = "neutral", parent: Optional[QWidget] = None) -> None:
        super().__init__(text, parent)
        self.setObjectName("Badge")
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.set_variant(variant)
        self._apply_metrics()

    def set_variant(self, variant: str) -> None:
        fg, bg = _BADGE.get(variant, _BADGE["neutral"])
        self.setStyleSheet(
            f"QLabel#Badge{{color:{fg};background:{bg};border-radius:99px;"
            f"padding:2px 9px;font-size:11px;font-weight:600;}}"
        )
        self._apply_metrics()

    def set_state(self, text: str, variant: str) -> None:
        self.setText(text)
        self.set_variant(variant)

    def _apply_metrics(self) -> None:
        font = QFont(self.font())
        font.setPixelSize(11)
        font.setWeight(QFont.Weight.DemiBold)
        metrics = QFontMetrics(font)
        width = metrics.horizontalAdvance(self.text() or "") + 22
        self.setFixedWidth(max(34, width))
        self.setFixedHeight(20)

    def showEvent(self, event) -> None:  # noqa: N802
        self._apply_metrics()
        super().showEvent(event)


# ---------------------------------------------------------------- 按钮
def button(text: str = "", *, kind: str = "secondary", icon_name: str = "",
           parent: Optional[QWidget] = None) -> QPushButton:
    """kind: primary / secondary / ghost / danger / icon / chip。"""
    object_name = {"primary": "Primary", "ghost": "Ghost", "chip": "Chip"}.get(kind)
    widget = kit_btn(text, object_name)
    if parent is not None:
        widget.setParent(parent)
    if kind == "icon":
        widget.setFixedSize(32, 32)
        widget.setText("")
    if kind == "danger":
        widget.setStyleSheet(f"color:{T.danger};border-color:{T.border};")
    if icon_name:
        color = T.on_accent if kind == "primary" else (T.text3 if kind == "chip" else T.text2)
        icons_pkg.set_button_icon(widget, icon_name, color, 14 if kind == "chip" else 16)
    return widget


def chip(text: str, *, checkable: bool = False, icon_name: str = "",
         parent: Optional[QWidget] = None) -> QPushButton:
    """筛选/模式胶囊。Kit qss 只有 `#Chip` 常态样式，选中态在下面按 token 补。"""
    widget = button(text, kind="chip", icon_name=icon_name, parent=parent)
    widget.setCheckable(checkable)
    if checkable:
        widget.toggled.connect(lambda on, w=widget: _paint_chip_checked(w, on))
    return widget


def _paint_chip_checked(widget: QPushButton, on: bool) -> None:
    if on:
        widget.setStyleSheet(
            f"QPushButton{{background:{T.accent_soft};border:1px solid {T.accent};"
            f"border-radius:15px;min-height:30px;padding:0 12px;color:{T.text};}}"
        )
    else:
        widget.setStyleSheet("")


# ---------------------------------------------------------------- 页眉
class PageHeader(QWidget):
    """每页统一页眉：Kit `PageTitle` + `Muted` 副标题，右侧操作顶对齐。"""

    def __init__(self, title: str, subtitle: str = "", parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(16)
        left = QVBoxLayout()
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(2)
        self.title_lbl = kit_label(title, "PageTitle")
        left.addWidget(self.title_lbl)
        self.sub_lbl = kit_label(subtitle, "Muted", wrap=True)
        self.sub_lbl.setVisible(bool(subtitle))
        left.addWidget(self.sub_lbl)
        root.addLayout(left, 1)
        self.actions = QHBoxLayout()
        self.actions.setContentsMargins(0, 0, 0, 0)
        self.actions.setSpacing(8)
        self.actions.setAlignment(Qt.AlignmentFlag.AlignTop)
        root.addLayout(self.actions)

    def add_action(self, widget: QWidget) -> None:
        self.actions.addWidget(widget)

    def set_subtitle(self, text: str) -> None:
        self.sub_lbl.setText(text)
        self.sub_lbl.setVisible(bool(text))


# ---------------------------------------------------------------- 空状态
class EmptyState(QWidget):
    """空状态：图标 + 标题 + 说明 + 可选操作（Kit 文字层级）。"""

    def __init__(self, text: str, hint: str = "", *, icon_name: str = "spark",
                 action: Optional[QWidget] = None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 32, 24, 32)
        root.setSpacing(8)
        root.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pm = icons_pkg.pixmap(icon_name, T.text3, 28)
        if pm is not None:
            ic = QLabel()
            ic.setPixmap(pm)
            ic.setAlignment(Qt.AlignmentFlag.AlignCenter)
            root.addWidget(ic)
        self.title_lbl = label(text, kind="CardTitle", wrap=True)
        self.title_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        root.addWidget(self.title_lbl)
        if hint:
            sub = label(hint, kind="CardSub", wrap=True)
            sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
            root.addWidget(sub)
        if action is not None:
            row = QHBoxLayout()
            row.addStretch(1)
            row.addWidget(action)
            row.addStretch(1)
            root.addLayout(row)

    def set_text(self, text: str) -> None:
        self.title_lbl.setText(text)


__all__ = [
    "PAGE_MARGINS", "page_margins", "label", "Card", "Badge", "button", "chip",
    "PageHeader", "EmptyState",
]
