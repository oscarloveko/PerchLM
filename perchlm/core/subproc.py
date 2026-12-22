"""后台子进程启动辅助（Windows 下隐藏控制台窗口，避免任务栏一闪而过的黑框）。"""

from __future__ import annotations

import subprocess
import sys
from typing import Any, Dict


def hidden_kwargs() -> Dict[str, Any]:
    """返回隐藏控制台窗口所需的 subprocess 关键字参数。

    在 Windows 上等同于 CREATE_NO_WINDOW + SW_HIDE；其他平台返回空字典。
    """
    if sys.platform == "win32":
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = subprocess.SW_HIDE
        return {
            "creationflags": subprocess.CREATE_NO_WINDOW,
            "startupinfo": startupinfo,
        }
    return {}
