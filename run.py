"""PerchLM 统一启动入口（GUI + 可选 stdio MCP Server 模式）。"""

from __future__ import annotations

import sys
import threading
import traceback
from datetime import datetime
from pathlib import Path
from typing import Optional

ROOT_DIR = Path(__file__).resolve().parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


def install_crash_logging(
    *,
    show_dialog: bool = True,
    log_dir: Optional[Path] = None,
) -> Path:
    """把未捕获异常写入 ``~/.perchlm/logs/crash.log``，窗口模式下同时弹窗提示。"""
    directory = Path(log_dir) if log_dir is not None else (Path.home() / ".perchlm" / "logs")
    log_path = directory / "crash.log"

    def _append(text: str) -> None:
        try:
            directory.mkdir(parents=True, exist_ok=True)
            with log_path.open("a", encoding="utf-8") as fh:
                fh.write(text)
                if not text.endswith("\n"):
                    fh.write("\n")
        except Exception:
            pass

    def _notify() -> None:
        if not show_dialog:
            return
        try:
            from PySide6.QtWidgets import QApplication, QMessageBox
        except Exception:
            return
        try:
            if QApplication.instance() is not None:
                QMessageBox.critical(
                    None,
                    "PerchLM 发生错误",
                    f"程序遇到未预期的错误，已记录到：\n{log_path}\n\n"
                    "请保留这个日志文件，用于反馈问题。",
                )
        except Exception:
            pass

    def _excepthook(exc_type, exc_value, exc_tb) -> None:
        text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        _append(f"\n[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] uncaught exception\n{text}")
        try:
            if sys.stderr is not None:
                sys.__excepthook__(exc_type, exc_value, exc_tb)
        except Exception:
            pass
        _notify()

    def _thread_excepthook(args) -> None:
        text = "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback))
        thread_name = getattr(args.thread, "name", "") if args.thread else ""
        _append(
            f"\n[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] uncaught thread exception ({thread_name})\n{text}"
        )

    sys.excepthook = _excepthook
    threading.excepthook = _thread_excepthook
    return log_path


def main() -> int:
    from perchlm.core.config import migrate_legacy_home

    migrate_legacy_home()
    is_mcp_server = "--mcp-server" in sys.argv[1:]
    install_crash_logging(show_dialog=not is_mcp_server)

    # 同一个 PerchLM.exe 既能启动桌面界面，也能作为 stdio MCP Server 被外部客户端调用。
    if is_mcp_server:
        from mcp_server import main as run_mcp_server

        run_mcp_server()
        return 0
    from perchlm.ui.main_window import launch_desktop_app

    return launch_desktop_app()


if __name__ == "__main__":
    raise SystemExit(main())
