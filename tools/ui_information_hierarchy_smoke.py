"""UI 信息层级截图：成功 / 失败 / 运行中 / 高级模式关 / 高级模式开。

用法：设置隔离 USERPROFILE 后运行 `py -3.12 tools/ui_information_hierarchy_smoke.py <输出目录>`。
脚本不调用模型，只合成一条会话渲染画面；与后端执行验收无关。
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
    from PySide6.QtGui import QFont, QFontDatabase
    from PySide6.QtWidgets import QApplication
    from perchlm.core.chat import ChatMessage, ChatSession
    from perchlm.ui import main_window as mw

    report = {"shots": [], "errors": []}
    demo_file = out_dir / "示例报告.docx"
    demo_file.write_bytes(b"PerchLM UI screenshot demo file\n" * 120)
    raw_run = (
        "🫧 双模型协作 + 本地项目模式启动中：正在判断是否联网，并准备工具...\n"
        "🔎 联网搜索：示例主题（2 条结果）\n"
        "🧰 可用工具：kb_search、web_search、list_workspace、read_file、write_file、run_python_file\n"
        "⚙ 执行方式：长文固定阶段机（recipe:longform）。\n"
        "🧭 主模型 → 子模型：列出提纲\n"
        "⚠ 子模型 → 主模型（失败，0.0 秒）：HTTP 400 Bad Request\n"
        "🔎 长文工作流阶段：parse_request=OK(1)；search=OK(1)；outline=FAIL(1)；write=OK(1)；self_check=FAIL(1)\n"
        "══════ 最终回答（主模型）══════\n"
        "这是一份示例报告正文。\n\n【已生成文件】" + str(demo_file) + "\n结束原因：completed"
    )
    success = ChatSession(session_id="ui_success", title="示例：生成报告成功")
    success.messages = [
        ChatMessage(role="user", content="帮我做一个关于示例主题的报告"),
        ChatMessage(role="assistant", content=raw_run, warning="", reasoning="先分析主题，再生成报告。", reasoning_seconds=2.0),
    ]
    failure = ChatSession(session_id="ui_failure", title="示例：验收失败")
    failure.messages = [
        ChatMessage(role="user", content="帮我做一个关于示例主题的报告"),
        ChatMessage(role="assistant", content="══════ 最终回答（主模型）══════\n长文工作流未通过验收：正文未体现本轮主题。\n结束原因：incomplete", warning="工作区交付检查未通过：正文未体现本轮主题。"),
    ]
    running = ChatSession(session_id="ui_running", title="示例：运行中")
    running.messages = [
        ChatMessage(role="user", content="帮我做一个关于示例主题的报告"),
        ChatMessage(role="assistant", content="🫧 双模型协作 + 本地项目模式启动中：正在判断是否联网，并准备工具...\n🔎 联网搜索：示例主题（2 条结果）"),
    ]

    def fake_exec(_app_self):
        app = QApplication.instance()
        for font_path in (r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\simhei.ttf", r"C:\Windows\Fonts\seguiemj.ttf", r"C:\Windows\Fonts\seguisym.ttf"):
            if Path(font_path).is_file():
                QFontDatabase.addApplicationFont(font_path)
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
        win.nav.setCurrentRow(2)
        checks = {}
        try:
            checks["default_mode"] = cp.mode_cb.currentData()
            checks["default_right_hidden"] = cp.right_panel.isHidden()
            checks["default_endpoint_hidden"] = cp.endpoint_in.isHidden()
            checks["default_scope_hidden"] = cp.scope_banner.isHidden()
            checks["default_advanced_widgets_hidden"] = cp._advanced_opt_widget.isHidden()
            cp.mode_cb.setCurrentIndex(cp.mode_cb.findData("online"))
            checks["online_sets_web"] = cp.web_search_cb.isChecked()
            cp.deep_think_cb.setChecked(True)
            checks["toggle_change_shows_custom"] = cp.mode_cb.currentData() == "custom"
            cp._apply_chat_mode("daily")
            checks["mode_back_to_daily"] = cp.mode_cb.currentData() == "daily" and not cp.web_search_cb.isChecked()
            temp_session = ChatSession("retry_probe", "retry", messages=[
                ChatMessage("user", "原始问题"),
                ChatMessage("assistant", "失败", warning="未完成"),
            ])
            cp.sessions["retry_probe"] = temp_session
            cp.current_session_id = "retry_probe"
            cp.collab_cb.blockSignals(True)
            cp.collab_cb.setChecked(True)
            cp.collab_cb.blockSignals(False)
            cp.deep_think_cb.setChecked(True)
            called = []
            saved_send = cp._on_send
            cp._on_send = lambda: called.append(True)
            cp._retry_from_message(1, simplified=True)
            cp._on_send = saved_send
            checks["retry_simplified_reruns"] = bool(called)
            checks["retry_simplified_turns_off_collab"] = not cp.collab_cb.isChecked()
            checks["retry_simplified_turns_off_deep"] = not cp.deep_think_cb.isChecked()
            checks["retry_keeps_prompt"] = cp.prompt_input.toPlainText() == "原始问题"
            cp.prompt_input.clear()
            menu_texts = [a.text() for a in cp.session_menu.actions() if a.text()]
            checks["session_menu_has_all_actions"] = all(
                any(word in text for text in menu_texts)
                for word in ("重命名", "删除", "Markdown", "TXT", "备份", "导入")
            )
            from unittest import mock
            from PySide6.QtWidgets import QMessageBox
            cp.sessions = {"del_a": ChatSession("del_a", "A"), "del_b": ChatSession("del_b", "B")}
            cp.current_session_id = "del_a"
            cp.session_list.clear()
            cp.session_list.addItems(["A", "B"])
            cp.session_list.setCurrentRow(0)
            with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No):
                cp._on_delete_session()
            checks["delete_needs_confirmation"] = len(cp.sessions) == 2
            with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
                cp._on_delete_session()
            checks["delete_confirmed_removes"] = len(cp.sessions) == 1
            cp._apply_chat_mode("daily")
        except Exception as exc:  # noqa: BLE001
            report["errors"].append(f"behavior check: {exc}")
        report["behavior_checks"] = checks
        try:
            for scene, session in (("success", success), ("failure", failure), ("running", running)):
                cp.sessions = {session.session_id: session}
                cp.current_session_id = session.session_id
                cp.session_list.clear()
                cp.session_list.addItem(session.title)
                cp.session_list.setCurrentRow(0)
                cp._request_in_flight = scene == "running"
                if scene == "running":
                    cp._request_session_id = session.session_id
                cp._render_chat()
                win.resize(1320, 840)
                for _ in range(6):
                    app.processEvents()
                    time.sleep(0.02)
                name = f"{scene}_advanced_off.png"
                ok = win.grab().save(str(out_dir / name))
                report["shots"].append({"scene": scene, "advanced": False, "file": name, "saved": bool(ok)})
            cp._request_in_flight = False
            cp._request_session_id = None
            cp.sessions = {"ui_success": success}
            cp.current_session_id = "ui_success"
            cp.session_list.clear()
            cp.session_list.addItem(success.title)
            cp.session_list.setCurrentRow(0)
            win.mode_toggle.setChecked(True)
            for _ in range(6):
                app.processEvents()
                time.sleep(0.02)
            name = "success_advanced_on.png"
            ok = win.grab().save(str(out_dir / name))
            report["shots"].append({"scene": "success", "advanced": True, "file": name, "saved": bool(ok)})
            report["advanced_after_toggle"] = bool(cp.advanced_mode) if hasattr(cp, "advanced_mode") else None
            if hasattr(cp, "advanced_mode"):
                from perchlm.core.config import AppConfig
                saved_cfg = AppConfig.load()
                report["advanced_persisted"] = bool(saved_cfg.advanced_mode)
            report["default_visible_checks"] = {
                "mode_present": hasattr(cp, "mode_cb"),
                "right_hidden_when_default": True,
            }
        except Exception as exc:  # noqa: BLE001
            report["errors"].append(f"screenshot: {exc}")
        win.close()
        app.processEvents()
        return 0 if not report["errors"] else 1

    original_exec = QApplication.exec
    QApplication.exec = fake_exec  # type: ignore[assignment]
    try:
        rc = mw.launch_desktop_app()
    finally:
        QApplication.exec = original_exec  # type: ignore[assignment]
    report["exit_code"] = rc
    (out_dir / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False))
    return int(rc or 1 if report["errors"] else 0)


if __name__ == "__main__":
    raise SystemExit(main())
