"""文件交付的用户交互：用系统默认应用打开、打开方式对话框、资源管理器定位。

只做操作系统 shell 调用；不涉及任务验收、工具执行或推理。
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def reveal_in_explorer(target: Path) -> bool:
    """在资源管理器中定位并选中文件（旧版行为）；非 Windows 打开所在目录。"""
    target = Path(target)
    try:
        if sys.platform.startswith("win"):
            if target.is_file():
                subprocess.Popen(["explorer.exe", f"/select,{os.path.normpath(str(target))}"])
            else:
                subprocess.Popen(["explorer.exe", os.path.normpath(str(target))])
            return True
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices

        folder = target if target.is_dir() else target.parent
        return bool(QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))))
    except Exception:
        return False


def open_with_dialog(target: Path) -> bool:
    """调起系统「打开方式」对话框（Windows：OpenAs_RunDLL）。"""
    target = Path(target)
    try:
        if sys.platform.startswith("win"):
            subprocess.Popen(["rundll32.exe", "shell32.dll,OpenAs_RunDLL", str(target)])
            return True
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices

        return bool(QDesktopServices.openUrl(QUrl.fromLocalFile(str(target))))
    except Exception:
        return False
