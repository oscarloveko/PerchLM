"""生成 GitHub 发布用截图：中文字体、中性示例路径、深色主题。

用法：py -3.12 tools/github_screenshots.py <输出目录> [--demo-file C:\\Users\\Public\\Documents\\示例报告.docx]
不访问网络、不调用模型；只构造示例会话渲染。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("out_dir")
    ap.add_argument("--demo-file", default=str(Path.home() / "Documents" / "示例报告.docx"))
    args = ap.parse_args()
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    demo = Path(args.demo_file)
    try:
        demo.parent.mkdir(parents=True, exist_ok=True)
        demo.write_bytes(b"PerchLM screenshot sample\n" * 200)
    except Exception:
        demo = out / "示例报告.docx"
        demo.write_bytes(b"sample\n" * 200)

    from PySide6.QtGui import QFont, QFontDatabase
    from PySide6.QtWidgets import QApplication
    from perchlm.core.chat import ChatMessage, ChatSession
    from perchlm.ui import main_window as mw

    report = {"shots": [], "errors": []}
    run_log = (
        "🫧 双模型协作 + 本地项目模式启动中：正在判断是否联网，并准备工具...\n"
        "🔎 联网搜索：月球基地建设（2 条结果）\n"
        "🧰 可用工具：kb_search、web_search、list_workspace、read_file、write_file\n"
        "⚙ 执行方式：长文固定阶段机（recipe:longform）。\n"
        "🧭 主模型 → 子模型：列出提纲\n"
        "⚠ 子模型 → 主模型（失败，0.0 秒）：HTTP 400 Bad Request\n"
        "══════ 最终回答（主模型）══════\n"
        "这是一份示例报告正文。\n\n【已生成文件】" + str(demo) + "\n结束原因：completed"
    )
    success = ChatSession(session_id="shot_success", title="示例：生成周报")
    success.messages = [
        ChatMessage(role="user", content="帮我写一份关于本季度设备维护的周报，400 字，Word 版"),
        ChatMessage(role="assistant", content=run_log, reasoning="先确认主题与格式，再生成报告。", reasoning_seconds=2.0),
    ]
    failure = ChatSession(session_id="shot_failure", title="示例：验收未通过")
    failure.messages = [
        ChatMessage(role="user", content="帮我写一份关于本季度设备维护的周报，400 字，Word 版"),
        ChatMessage(
            role="assistant",
            content="══════ 最终回答（主模型）══════\n工作区交付检查未通过：正文没有覆盖本轮主题。\n结束原因：incomplete",
            warning="工作区交付检查未通过：正文没有覆盖本轮主题。",
        ),
    ]

    def fake_exec(_app_self):
        app = QApplication.instance()
        for font in (r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\seguiemj.ttf", r"C:\Windows\Fonts\seguisym.ttf"):
            if Path(font).is_file():
                QFontDatabase.addApplicationFont(font)
        app.setFont(QFont("Microsoft YaHei UI", 10))
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.05)
        wins = [w for w in app.topLevelWidgets() if w.__class__.__name__ == "PerchLMWindow"]
        if not wins:
            report["errors"].append("window not created")
            return 1
        win = wins[0]
        cp = win.chat_page

        def settle(times: int = 8) -> None:
            for _ in range(times):
                app.processEvents()
                time.sleep(0.03)

        def shot(name: str) -> None:
            settle()
            ok = win.grab().save(str(out / name))
            report["shots"].append({"file": name, "saved": bool(ok)})

        win.resize(1320, 840)
        settle()
        shot("01_market.png")

        win.nav.setCurrentRow(2)
        cp.sessions = {success.session_id: success, failure.session_id: failure}
        cp.current_session_id = success.session_id
        cp.session_list.clear()
        cp.session_list.addItems([success.title, failure.title])
        cp.session_list.setCurrentRow(0)
        cp._render_chat()
        shot("02_chat_success_simple.png")

        cp.current_session_id = failure.session_id
        cp.session_list.setCurrentRow(1)
        cp._render_chat()
        shot("03_chat_failure.png")

        cp.current_session_id = success.session_id
        cp.session_list.setCurrentRow(0)
        cp._render_chat()
        win.mode_toggle.setChecked(True)
        settle()
        shot("04_chat_advanced.png")
        win.mode_toggle.setChecked(False)
        settle()

        win.nav.setCurrentRow(1)
        shot("05_library.png")
        win.nav.setCurrentRow(4)
        shot("06_monitor.png")
        win.close()
        app.processEvents()
        return 0

    original = QApplication.exec
    QApplication.exec = fake_exec  # type: ignore[assignment]
    try:
        rc = mw.launch_desktop_app()
    finally:
        QApplication.exec = original  # type: ignore[assignment]
    report["exit_code"] = rc
    (out / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False))
    return int(rc or 0)


if __name__ == "__main__":
    raise SystemExit(main())
