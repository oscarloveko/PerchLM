"""逐页截图（改造前/后同口径）：8 个页面 × 指定分辨率，可选 DPI 缩放。

用法：
    py -3.12 tools/ui_screenshots.py <输出目录> --tag before
    py -3.12 tools/ui_screenshots.py <输出目录> --tag after --scales 1.0 1.25 1.5

只构造界面，不调用模型。字体使用 Windows 自带雅黑 + emoji，避免离屏乱码。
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

PAGES = [
    (0, "market"),
    (1, "library"),
    (2, "chat"),
    (3, "quantize"),
    (4, "monitor"),
    (5, "extensions"),
    (6, "settings"),
    (7, "guide"),
]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("out_dir")
    ap.add_argument("--tag", default="before")
    ap.add_argument("--sizes", nargs="*", default=["1280x720", "1920x1080", "2560x1440"])
    ap.add_argument("--scale", type=float, default=1.0)
    ap.add_argument("--demo-file", default=str(Path.home() / "Documents" / "示例报告.docx"))
    args = ap.parse_args()
    if args.scale != 1.0:
        os.environ["QT_SCALE_FACTOR"] = str(args.scale)
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)

    from PySide6.QtGui import QFont, QFontDatabase
    from PySide6.QtWidgets import QApplication
    from perchlm.core.chat import ChatMessage, ChatSession
    from perchlm.ui import main_window as mw

    demo = Path(args.demo_file)
    try:
        demo.parent.mkdir(parents=True, exist_ok=True)
        demo.write_bytes(b"PerchLM screenshot sample\n" * 200)
    except Exception:
        demo = out / "示例报告.docx"
        demo.write_bytes(b"sample\n" * 200)

    run_log = (
        "🫧 双模型协作 + 本地项目模式启动中：正在判断是否联网，并准备工具...\n"
        "🔎 联网搜索：月球基地建设（2 条结果）\n"
        "⚙ 执行方式：长文固定阶段机（recipe:longform）。\n"
        "🧭 主模型 → 子模型：列出提纲\n"
        "══════ 最终回答（主模型）══════\n"
        "这是一份示例报告正文。\n\n【已生成文件】" + str(demo) + "\n结束原因：completed"
    )
    session = ChatSession(session_id="shot_main", title="示例：生成周报")
    session.messages = [
        ChatMessage(role="user", content="帮我写一份关于本季度设备维护的周报，400 字，Word 版"),
        ChatMessage(role="assistant", content=run_log, reasoning="先确认主题与格式，再生成报告。", reasoning_seconds=2.0),
    ]
    failed = ChatSession(session_id="shot_fail", title="示例：验收未通过")
    failed.messages = [
        ChatMessage(role="user", content="帮我写一份关于本季度设备维护的周报，400 字，Word 版"),
        ChatMessage(
            role="assistant",
            content="══════ 最终回答（主模型）══════\n工作区交付检查未通过：正文没有覆盖本轮主题。\n结束原因：incomplete",
            warning="工作区交付检查未通过：正文没有覆盖本轮主题。",
        ),
    ]
    report = {"tag": args.tag, "scale": args.scale, "shots": [], "errors": []}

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
        cp.sessions = {session.session_id: session, failed.session_id: failed}
        cp.current_session_id = session.session_id
        try:
            cp.session_list.clear()
            cp.session_list.addItems([session.title, failed.title])
            cp.session_list.setCurrentRow(0)
            cp._render_chat()
        except Exception:
            pass

        def settle(times: int = 10) -> None:
            for _ in range(times):
                app.processEvents()
                time.sleep(0.03)

        for size in args.sizes:
            try:
                width, height = (int(x) for x in size.lower().split("x"))
            except ValueError:
                report["errors"].append(f"bad size {size}")
                continue
            win.resize(width, height)
            settle()
            for index, name in PAGES:
                win.nav.setCurrentRow(index)
                settle()
                file = f"{args.tag}_s{args.scale:g}_{size}_{index}_{name}.png"
                ok = win.grab().save(str(out / file))
                report["shots"].append({"file": file, "saved": bool(ok), "size": [width, height]})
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
    (out / f"report_{args.tag}_s{args.scale:g}.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps({"tag": args.tag, "scale": args.scale, "shots": len(report["shots"]), "errors": report["errors"]}, ensure_ascii=False))
    return int(rc or 0)


if __name__ == "__main__":
    raise SystemExit(main())
