"""Kit FileResultCard 的交互扩展（不修改 Kit 的 components.py）。

在 Kit 文件结果卡右侧增加一个线条图标下拉按钮：
- 选择应用打开… → 系统「打开方式」对话框
- 打开文件位置   → 资源管理器定位并选中该文件
卡片主体左键 → 等同「打开文件」；信号仍沿用 Kit 的 open_file / open_folder。
"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QMenu, QPushButton

from perchlm.ui.components import FileResultCard, _icon
from perchlm.ui.theme import T


class FileResultCardEx(FileResultCard):
    open_with = Signal()

    def __init__(self, filename, meta, parent=None):
        super().__init__(filename, meta, parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.menu = QMenu(self)
        self.act_open_with = self.menu.addAction("选择应用打开…")
        self.act_open_with.triggered.connect(lambda _=False: self.open_with.emit())
        self.act_location = self.menu.addAction("打开文件位置")
        self.act_location.triggered.connect(lambda _=False: self.open_folder.emit())
        self.more_btn = QPushButton(self)
        self.more_btn.setObjectName("Ghost")
        self.more_btn.setFixedSize(36, 36)
        self.more_btn.setIcon(_icon("chevron", T.text2, 18))
        self.more_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.more_btn.setToolTip("更多打开方式")
        self.more_btn.setMenu(self.menu)
        lay = self.layout()
        if lay is not None:
            lay.addWidget(self.more_btn)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.open_file.emit()
            event.accept()
            return
        super().mousePressEvent(event)
