"""离屏 UI 适配冒烟：在 1320×840 / 1256×669 / 838×471 三种窗口尺寸下逐页截图并检查滚动区。

用法（需 py -3.12，Windows 下先设好隔离的 USERPROFILE）：
    py -3.12 tools/ui_layout_smoke.py <截图输出目录>

不进入单元测试套件（需要 Qt 离屏平台和真实窗口构造）。
"""

from __future__ import annotations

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
    out_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "ui_shots"
    out_dir.mkdir(parents=True, exist_ok=True)

    from PySide6.QtWidgets import QApplication, QScrollArea

    from perchlm.ui import main_window as mw

    report: dict = {"sizes": {}, "errors": []}

    def fake_exec(app_self):
        app = QApplication.instance()
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.05)
        wins = [w for w in app.topLevelWidgets() if w.__class__.__name__ == "PerchLMWindow"]
        if not wins:
            report["errors"].append("window not created")
            return 1
        win = wins[0]
        # 离屏平台默认屏幕为 800×800，构造时 fit 得到的最小尺寸偏大；
        # 这里放宽最小尺寸，模拟 911×512 小屏上 fit_window_to_screen 计算出的最小尺寸（约 552×360）。
        win.setMinimumSize(480, 360)
        report["window_min_hint"] = [win.minimumSizeHint().width(), win.minimumSizeHint().height()]
        report["window_min_size"] = [win.minimumWidth(), win.minimumHeight()]
        report["pages_min_hint"] = [win.pages.minimumSizeHint().width(), win.pages.minimumSizeHint().height()]
        report["hw_card_min_hint"] = [win.hw_summary.parentWidget().minimumSizeHint().width(), win.hw_summary.parentWidget().minimumSizeHint().height()]
        report["page_min_hints"] = [
            [win.pages.widget(i).minimumSizeHint().width(), win.pages.widget(i).minimumSizeHint().height()]
            for i in range(win.pages.count())
        ]
        page_names = ["market", "library", "chat", "quantize", "monitor", "extensions", "settings", "guide"]
        sizes = [
            ("large_1320x840", 1320, 840), ("mid_1256x669", 1256, 669), ("small_838x471", 838, 471),
            ("hd_1280x720", 1280, 720), ("fhd_1920x1080", 1920, 1080), ("qhd_2560x1440", 2560, 1440),
        ]
        for label, width, height in sizes:
            win.resize(width, height)
            app.processEvents()
            per_page = {}
            for index, name in enumerate(page_names):
                win.nav.setCurrentRow(index)
                for _ in range(6):
                    app.processEvents()
                    time.sleep(0.01)
                wrapper = win.pages.widget(index)
                info: dict = {"is_scroll_area": isinstance(wrapper, QScrollArea)}
                if isinstance(wrapper, QScrollArea):
                    info["h_range"] = wrapper.horizontalScrollBar().maximum()
                    info["v_range"] = wrapper.verticalScrollBar().maximum()
                    info["viewport"] = [wrapper.viewport().width(), wrapper.viewport().height()]
                    inner = wrapper.widget()
                    info["inner_min"] = [inner.minimumSizeHint().width(), inner.minimumSizeHint().height()]
                    info["scroll_min_hint"] = [wrapper.minimumSizeHint().width(), wrapper.minimumSizeHint().height()]
                per_page[name] = info
                shot = win.grab()
                shot.save(str(out_dir / f"{label}_{index}_{name}.png"))
            report["sizes"][label] = {
                "window": [win.width(), win.height()],
                "pages": per_page,
                "nav_width": win.nav.width(),
                "chat_banner_visible": bool(
                    getattr(win.chat_page, "scope_banner", None) is not None
                    and win.chat_page.scope_banner.isVisible()
                ),
                "chat_banner_text": win.chat_page.scope_banner_lbl.text()[:80] if hasattr(win.chat_page, "scope_banner_lbl") else "",
            }
            # 切回对话页，检查对话页选项区滚动范围
            win.nav.setCurrentRow(2)
            for _ in range(6):
                app.processEvents()
                time.sleep(0.01)
            scroll = getattr(win.chat_page, "_options_scroll", None)
            if scroll is not None:
                report["sizes"][label]["chat_options_scroll"] = {
                    "v_range": scroll.verticalScrollBar().maximum(),
                    "height": scroll.height(),
                }
        # 长文横幅刷新测试：设置一个 scope 后看横幅内容
        try:
            from perchlm.core.conversation_state import build_request_scope

            scope = build_request_scope("写一篇关于月球基地建设方案的文章，要2000字 word版", [])
            win.chat_page._request_scope = scope
            win.chat_page._refresh_scope_banner()
            app.processEvents()
            report["banner_with_scope"] = win.chat_page.scope_banner_lbl.text()[:200]
            shot = win.grab()
            shot.save(str(out_dir / "banner_with_scope.png"))
            win.chat_page._on_clear_turn_scope()
            app.processEvents()
            report["banner_after_clear"] = win.chat_page.scope_banner_lbl.text()[:80]
        except Exception as exc:  # noqa: BLE001
            report["errors"].append(f"banner: {exc}")
        win.close()
        app.processEvents()
        return 0

    original_exec = QApplication.exec
    QApplication.exec = fake_exec  # type: ignore[assignment]
    try:
        rc = mw.launch_desktop_app()
    finally:
        QApplication.exec = original_exec  # type: ignore[assignment]
    report["exit_code"] = rc
    (out_dir / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: report[k] for k in ("errors", "exit_code") if k in report}, ensure_ascii=False))
    for label, item in report.get("sizes", {}).items():
        print(label, item["window"], "nav", item["nav_width"])
        for name, info in item["pages"].items():
            print("  ", name, info)
        print("   chat options scroll:", item.get("chat_options_scroll"))
    if "banner_with_scope" in report:
        print("banner:", report["banner_with_scope"])
    print("min hints:", report.get("window_min_hint"), report.get("window_min_size"), report.get("pages_min_hint"), report.get("hw_card_min_hint"))
    print("page min hints:", report.get("page_min_hints"))
    return int(rc or 0)


if __name__ == "__main__":
    raise SystemExit(main())
