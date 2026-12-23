"""v4.2.2 四问题修复证据截图（离屏真实控件 + 真实会话数据副本，非实机桌面点击）。

用法：py -3.12 tools/v422_fix_screenshots.py <输出目录>
"""
from __future__ import annotations

import os
import re
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main() -> int:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "eval_reports" / "v422_fix_shots"
    out.mkdir(parents=True, exist_ok=True)
    from PySide6.QtCore import QPoint, QTimer
    from PySide6.QtWidgets import QApplication, QPushButton

    from perchlm.ui import main_window as mw

    def fake_exec(_app_self):
        app = QApplication.instance()

        def settle(times: int = 12) -> None:
            for _ in range(times):
                app.processEvents()
                time.sleep(0.03)

        for _ in range(120):
            app.processEvents(); time.sleep(0.03)
        win = [w for w in app.topLevelWidgets() if w.__class__.__name__ == "PerchLMWindow"][0]
        cp = win.chat_page
        win.nav.setCurrentRow(2)
        settle()
        keys = list(cp.sessions.keys())
        fail_rows = [
            i for i in range(len(keys))
            if cp.sessions[keys[i]].messages and "结束原因：incomplete" in str(cp.sessions[keys[i]].messages[-1].content)
        ]
        fail_row = max(fail_rows, key=lambda i: len(str(cp.sessions[keys[i]].messages[-1].content)))
        fail_sid = keys[fail_row]
        ok_sid = next(sid for sid, s in cp.sessions.items() if s.messages and "【已生成文件】" in str(s.messages[-1].content))

        def select(row: int) -> None:
            cp.session_list.setCurrentRow(row)
            cp._on_session_selected(row)
            settle(14)

        def shot(name: str) -> None:
            settle(10)
            pm = win.grab()
            pm.save(str(out / name))
            print("saved", name, pm.width(), pm.height())

        def btn(widget, text):
            for b in widget.findChildren(QPushButton):
                if b.text() == text:
                    return b
            return None

        tmp_doc = Path(tempfile.gettempdir()) / "PerchLM_v4.2.2_周报示例.docx"
        tmp_doc.write_bytes(b"PK\x03\x04 PerchLM file card evidence placeholder")

        for width, height in ((1280, 760), (1920, 1080)):
            win.resize(width, height)
            settle(16)
            win.mode_toggle.setChecked(False)
            settle()
            select(fail_row)
            cp._run_details_expanded.discard((cp.sessions[fail_sid].session_id, len(cp.sessions[fail_sid].messages) - 1))
            cp._render_chat(); settle(14)
            shot(f"{width}_01_failure_card.png")
            cards = [c for c in cp._kit_cards if type(c).__name__ == "FailureCard"]
            if cards:
                btn(cards[0], "查看运行详情").click()
                settle(14)
                shot(f"{width}_02_details_expanded.png")
                cp._run_details_expanded.discard((cp.sessions[fail_sid].session_id, len(cp.sessions[fail_sid].messages) - 1))
                cp._render_chat(); settle()

            # 文件卡：使用真实存在的临时文件（示例会话的旧示例路径不在本机）
            ok_row = keys.index(ok_sid)
            select(ok_row)
            msg = cp.sessions[ok_sid].messages[-1]
            backup = str(msg.content)
            msg.content = re.sub(r"【已生成文件】[^\r\n]+", "", backup) + f"\n\n【已生成文件】{tmp_doc}"
            cp._render_chat(); settle(14)
            shot(f"{width}_03_file_card_simple_mode.png")
            fcards = [c for c in cp._kit_cards if type(c).__name__ == "FileResultCardEx"]
            if fcards:
                card = fcards[0]
                card.menu.popup(card.more_btn.mapToGlobal(QPoint(0, card.more_btn.height())))
                settle(10)
                menu_pm = card.menu.grab()
                menu_pm.save(str(out / f"{width}_04a_file_menu_popup.png"))
                shot(f"{width}_04b_file_card_with_menu_open.png")
                # 离屏平台菜单是独立顶层窗口，窗口 grab 不含它：把菜单画到窗口图上合成
                from PySide6.QtGui import QPainter, QPixmap

                base = QPixmap(str(out / f"{width}_04b_file_card_with_menu_open.png"))
                if menu_pm.width() > 40 and menu_pm.height() > 40 and base.width() > 0:
                    gpos = card.more_btn.mapToGlobal(QPoint(0, card.more_btn.height()))
                    wpos = win.mapFromGlobal(gpos)
                    painter = QPainter(base)
                    # 贴近右边时像真实弹出菜单一样向左展开，避免被窗口右缘裁掉
                    mx = min(wpos.x(), base.width() - menu_pm.width() - 6)
                    my = min(wpos.y(), base.height() - menu_pm.height() - 6)
                    painter.drawPixmap(max(0, mx), max(0, my), menu_pm)
                    painter.end()
                    base.save(str(out / f"{width}_04_menu_open_composited.png"))
                card.menu.close()
                settle()

            win.mode_toggle.setChecked(True)
            settle(18)
            shot(f"{width}_05_advanced_drawer.png")
            win.mode_toggle.setChecked(False)
            msg.content = backup
            cp._render_chat(); settle()

        win.close()
        settle(4)
        app.quit()
        return 0

    orig = QApplication.exec
    QApplication.exec = fake_exec
    try:
        mw.launch_desktop_app()
    finally:
        QApplication.exec = orig
    for p in sorted(out.glob("*.png")):
        print(p.name, p.stat().st_size)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
