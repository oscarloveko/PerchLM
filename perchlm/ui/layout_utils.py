"""屏幕适配工具：窗口/对话框按可用屏幕限幅、居中，页面内容加滚动条。

设计目标：
- 小屏或高缩放（例如 1366×768 @150%，Qt 逻辑可用区只有 ~910×512）时，
  窗口不能写死 1320×840 把标题栏（关闭/最小化按钮）顶出屏幕。
- 任何页面内容（长工具栏、多行设置、图表）在小窗口里都不能被裁切，
  至少可以滚动到；能完整放下时不出现多余滚动条。

本模块顶层不 import PySide6，纯函数 clamp_size 可在无 Qt 环境单元测试。
"""

from __future__ import annotations

from typing import Any, Optional, Tuple

#: 窗口默认/最小尺寸
WINDOW_PREF_W = 1320
WINDOW_PREF_H = 840
WINDOW_MIN_W = 960
WINDOW_MIN_H = 600
#: 对话框最小尺寸
DIALOG_MIN_W = 420
DIALOG_MIN_H = 320
#: 窗口最多占可用屏幕（宽高）的比例，给系统标题栏/任务栏留余量
SCREEN_FILL = 0.92


def clamp_size(
    avail_w: Any,
    avail_h: Any,
    pref_w: Any,
    pref_h: Any,
    min_w: Any = 0,
    min_h: Any = 0,
    *,
    fill: float = SCREEN_FILL,
) -> Tuple[int, int]:
    """把首选窗口尺寸限制在可用区 * fill 以内。

    纯函数（不依赖 Qt），便于单元测试。规则：
    1. 首选尺寸超过 可用区*fill 时取 可用区*fill；
    2. 下限 min_w/min_h 也随可用区让步，绝不把窗口撑得比可用区还大；
    3. 最终宽高一定 <= 可用区宽高。
    """
    aw = max(1, int(avail_w or 1))
    ah = max(1, int(avail_h or 1))
    pw = max(1, int(pref_w or 1))
    ph = max(1, int(pref_h or 1))
    cap_w = max(1, int(aw * fill))
    cap_h = max(1, int(ah * fill))
    # 下限同样受 cap 约束：小屏上最小尺寸不能让窗口贴满整个可用区（标题栏/边框需要余量）
    lo_w = max(1, min(int(min_w or 1), cap_w))
    lo_h = max(1, min(int(min_h or 1), cap_h))
    w = max(lo_w, min(pw, cap_w))
    h = max(lo_h, min(ph, cap_h))
    return min(w, aw), min(h, ah)


def available_geometry() -> Optional[Any]:
    """光标所在屏幕（没有鼠标定位时用主屏）的可用区域（不含任务栏）。"""
    try:
        from PySide6.QtGui import QCursor, QGuiApplication
    except Exception:
        return None
    if QGuiApplication.instance() is None:
        return None
    screen = None
    try:
        screen = QGuiApplication.screenAt(QCursor.pos())
    except Exception:
        screen = None
    if screen is None:
        try:
            screen = QGuiApplication.primaryScreen()
        except Exception:
            screen = None
    if screen is None:
        return None
    try:
        return screen.availableGeometry()
    except Exception:
        return None


def fit_window_to_screen(
    win: Any,
    pref_w: int = WINDOW_PREF_W,
    pref_h: int = WINDOW_PREF_H,
    min_w: int = WINDOW_MIN_W,
    min_h: int = WINDOW_MIN_H,
) -> Optional[Any]:
    """按当前屏幕可用区限幅并居中；返回使用的可用区（拿不到屏幕时为 None）。"""
    geo = available_geometry()
    if geo is None:
        win.resize(int(pref_w), int(pref_h))
        win.setMinimumSize(int(min_w), int(min_h))
        return None
    w, h = clamp_size(geo.width(), geo.height(), pref_w, pref_h, min_w, min_h)
    # 最小尺寸不能大于限幅后的尺寸，否则在极小屏上窗口又会被撑出屏幕
    win.setMinimumSize(
        min(int(min_w), max(480, int(w * 0.75))),
        min(int(min_h), max(360, int(h * 0.75))),
    )
    win.resize(w, h)
    x = int(geo.x()) + max(0, (int(geo.width()) - w) // 2)
    y = int(geo.y()) + max(0, (int(geo.height()) - h) // 2)
    win.move(x, y)
    return geo


def fit_dialog(dlg: Any, w: int, h: int, *, min_w: int = DIALOG_MIN_W, min_h: int = DIALOG_MIN_H) -> None:
    """对话框按屏幕可用区限幅，尽量居中在父窗口内，保证按钮不跑出屏幕。"""
    geo = None
    parent = None
    try:
        parent = dlg.parentWidget()
    except Exception:
        parent = None
    if parent is not None:
        try:
            geo = parent.screen().availableGeometry()
        except Exception:
            geo = None
    if geo is None:
        geo = available_geometry()
    if geo is None:
        dlg.resize(int(w), int(h))
        return
    fw, fh = clamp_size(geo.width(), geo.height(), w, h, min_w, min_h)
    dlg.resize(fw, fh)
    # 居中到父窗口（父窗口在屏幕内时），再兜底夹回可用区
    cx, cy = int(geo.x()) + int(geo.width()) // 2, int(geo.y()) + int(geo.height()) // 2
    if parent is not None:
        try:
            fg = parent.window().frameGeometry()
            if fg.width() > 0 and fg.height() > 0:
                cx, cy = fg.x() + fg.width() // 2, fg.y() + fg.height() // 2
        except Exception:
            pass
    x = cx - fw // 2
    y = cy - fh // 2
    x = max(int(geo.x()), min(x, int(geo.x()) + int(geo.width()) - fw))
    y = max(int(geo.y()), min(y, int(geo.y()) + int(geo.height()) - fh))
    dlg.move(x, y)


def make_scrollable(widget: Any) -> Any:
    """把页面/块包进 QScrollArea：能放下时不滚动，放不下时出现滚动条而不裁切。"""
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QFrame, QScrollArea

    scroll = QScrollArea()
    scroll.setObjectName("PageScroll")
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setWidget(widget)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
    scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
    scroll.setStyleSheet(
        "QScrollArea#PageScroll, QScrollArea#PageScroll > QWidget, "
        "QScrollArea#PageScroll > QWidget > QWidget { background: transparent; border: none; }"
    )
    scroll.viewport().setAutoFillBackground(False)
    return scroll


class SizedScrollArea:
    """工厂：返回一个“高度只按内容需要申请、空间不足时可收缩滚动”的 QScrollArea。

    用于对话页的选项控制区：窗口高时完整显示，窗口矮时只滚动选项，
    聊天消息区和输入框保持可见。
    """

    @staticmethod
    def create(widget: Any, *, min_height: int = 88) -> Any:
        from PySide6.QtCore import QSize, Qt
        from PySide6.QtWidgets import QFrame, QScrollArea

        class _SizedScroll(QScrollArea):
            def sizeHint(self) -> QSize:  # noqa: N802
                inner = self.widget()
                if inner is None:
                    return super().sizeHint()
                hint = inner.sizeHint()
                if not hint.isValid():
                    return super().sizeHint()
                # 留一点余量：布局刚建立时 hint 可能比稳定后少 10 来像素，
                # 否则默认窗口大小下也会出现一条几乎看不出来的滚动条。
                return QSize(hint.width() + 2, hint.height() + 18)

        scroll = _SizedScroll()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(widget)
        scroll.setMinimumHeight(min_height)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        return scroll
