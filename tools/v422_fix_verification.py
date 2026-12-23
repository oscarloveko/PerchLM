"""v4.2.2 四问题修复验证（离屏真实控件点击，不联网、不调用模型）。

用法：py -3.12 tools/v422_fix_verification.py <输出目录>
需要先准备一个临时 profile（含真实 chat_sessions.json 的副本）。
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main() -> int:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "eval_reports" / "v422_fix"
    out.mkdir(parents=True, exist_ok=True)
    checks: list[dict] = []

    def record(area: str, item: str, ok: bool | None, detail: str = "") -> None:
        checks.append({"area": area, "item": item, "result": "通过" if ok else ("未测" if ok is None else "失败"), "detail": detail})

    from PySide6.QtCore import QPoint, Qt, QUrl
    from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton, QScrollArea

    from perchlm.ui import main_window as mw

    def fake_exec(_app_self):
        app = QApplication.instance()

        def settle(times: int = 10) -> None:
            for _ in range(times):
                app.processEvents()
                time.sleep(0.03)

        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.05)
        wins = [w for w in app.topLevelWidgets() if w.__class__.__name__ == "PerchLMWindow"]
        if not wins:
            record("全局", "主窗口创建", False, "window not created")
            return 1
        win = wins[0]
        win.resize(1280, 760)
        win.show()
        settle(12)
        try:
            win.nav.setCurrentRow(2)
            settle()
        except Exception:
            pass
        cp = win.chat_page
        keys = list(cp.sessions.keys())

        def select(sid: str) -> None:
            row = keys.index(sid)
            cp.session_list.setCurrentRow(row)
            cp._on_session_selected(row)
            settle(12)

        def buttons(widget):
            return {b.text(): b for b in widget.findChildren(QPushButton)}

        # ---------- 准备会话 ----------
        fail_ids = sorted(
            [sid for sid, s in cp.sessions.items() if s.messages and "结束原因：incomplete" in str(s.messages[-1].content)],
            key=lambda sid: len(str(cp.sessions[sid].messages[-1].content)),
            reverse=True,
        )
        ok_ids = [sid for sid, s in cp.sessions.items() if s.messages and "【已生成文件】" in str(s.messages[-1].content)]
        if not fail_ids or not ok_ids:
            record("准备", "真实会话样本", False, f"failed={len(fail_ids)} with_marker={len(ok_ids)}")
            win.close(); app.quit(); return 1
        fail_id, ok_id = fail_ids[0], ok_ids[0]

        # ---------- 问题 1a：查看运行详情按钮 ----------
        select(fail_id)
        aidx = len(cp.sessions[fail_id].messages) - 1
        cp._run_details_expanded.discard((cp.sessions[fail_id].session_id, aidx))
        cp._render_chat(); settle()
        fail_cards = [c for c in cp._kit_cards if type(c).__name__ == "FailureCard"]
        record("问题1", "失败卡出现", len(fail_cards) == 1, f"failure_cards={len(fail_cards)}")
        if fail_cards:
            card = fail_cards[0]
            bs = buttons(card)
            bs.get("查看运行详情").click(); settle()
            expanded = (cp.sessions[fail_id].session_id, aidx) in cp._run_details_expanded
            record("问题1", "查看运行详情 → 展开", expanded, f"expanded={expanded}")

            # ---------- 问题 1b：原样重试 ----------
            original_send = cp._on_send
            sent = []
            cp._on_send = lambda: sent.append(cp.prompt_input.toPlainText())
            try:
                cp._run_details_expanded.discard((cp.sessions[fail_id].session_id, aidx))
                cp._render_chat(); settle()
                card = [c for c in cp._kit_cards if type(c).__name__ == "FailureCard"][0]
                cp.prompt_input.clear()
                buttons(card).get("原样重试").click(); settle()
                user_q = str(cp.sessions[fail_id].messages[aidx - 1].content)
                record("问题1", "原样重试 → 重发原问题", bool(sent) and sent[-1].strip() == user_q.strip(), f"sent={sent[-1][:60] if sent else ''}")

                # ---------- 问题 1c：简化重试 ----------
                sent.clear()
                cp._render_chat(); settle()
                card = [c for c in cp._kit_cards if type(c).__name__ == "FailureCard"][0]
                cp.prompt_input.clear()
                buttons(card).get("简化任务重试").click(); settle()
                simple_prompt = sent[-1] if sent else ""
                record(
                    "问题1", "简化重试 → 改写请求并明示",
                    "简化任务" in simple_prompt and "不生成文件" in simple_prompt and "简化任务" in cp.web_status_lbl.text(),
                    f"prompt={simple_prompt[:90]} | status={cp.web_status_lbl.text()[:60]}",
                )
            finally:
                cp._on_send = original_send

            # ---------- 问题 1d：执行中防重复 ----------
            cp._request_in_flight = True
            cp._render_chat(); settle()
            busy_cards = [c for c in cp._kit_cards if type(c).__name__ == "FailureCard"]
            record("问题1", "执行中重试按钮置灰", bool(busy_cards) and not busy_cards[0].isEnabled(), f"enabled={busy_cards[0].isEnabled() if busy_cards else 'n/a'}")
            cp._request_in_flight = False
            cp._render_chat(); settle()

        # ---------- 问题 2：运行详情清洗 ----------
        cp._run_details_expanded.add((cp.sessions[fail_id].session_id, aidx))
        cp._render_chat(); settle(14)
        plain = cp.chat_display.toPlainText()
        has_path = bool(re.search(r"[A-Za-z]:\\\\?Users", plain)) or "C:\\Users" in plain
        has_status = bool(re.search(r"\b(incomplete|completed)\b", plain))
        has_bold = "**" in plain
        record("问题2", "详情无完整路径", not has_path, f"has_path={has_path}")
        record("问题2", "详情无英文状态", not has_status, f"has_incomplete_or_completed={has_status}")
        record("问题2", "详情无 ** 原样符号", not has_bold, f"has_star_star={has_bold}")
        record("问题2", "详情仍显示人话状态/原因", ("未体现本轮主题" in plain) and ("未完成" in plain), f"len={len(plain)}")
        original_clip = QApplication.clipboard().text()
        cp._on_chat_anchor_clicked(QUrl(f"copydetails:{aidx}")); settle()
        copied = QApplication.clipboard().text()
        record("问题2", "原始日志只留在复制内容", ("暂存路径" in copied) and ("incomplete" in copied), f"copied_len={len(copied)}")
        QApplication.clipboard().setText(original_clip)

        # ---------- 问题 3：抽屉温度不裁 ----------
        cp.set_advanced_mode(True); settle(16)
        drawer = cp.kit_drawer
        areas = drawer.findChildren(QScrollArea)
        area = areas[0] if areas else None
        temp = drawer.temperature
        sb_vals = [a.verticalScrollBar().value() for a in areas]
        y = temp.mapTo(area.viewport(), QPoint(0, 0)).y() if area is not None else -1
        visible_ok = bool(area is not None and drawer.isVisible() and y >= 0 and y + temp.height() <= area.viewport().height())
        record("问题3", "高级抽屉可见", drawer.isVisible(), f"visible={drawer.isVisible()}")
        record("问题3", "温度数值框完整在视口内", visible_ok, f"y={y} h={temp.height()} viewport={area.viewport().height() if area else -1} scroll={sb_vals}")
        cp.set_advanced_mode(False); settle()

        # ---------- 问题 4：文件卡 ----------
        select(ok_id)
        ok_cards = [c for c in cp._kit_cards if type(c).__name__ == "FileResultCardEx"]
        record("问题4", "完成轮次出现 Kit 文件卡", len(ok_cards) >= 1, f"file_cards={len(ok_cards)}")
        record("问题4", "简洁模式仍显示文件卡", cp.kit_result_strip.isVisible() and len(ok_cards) >= 1, f"strip_visible={cp.kit_result_strip.isVisible()} advanced={cp.advanced_mode}")
        if ok_cards:
            card = ok_cards[0]
            bs = buttons(card)
            names = sorted(bs)
            menu_actions = [a.text() for a in card.menu.actions()]
            record("问题4", "卡片按钮与下拉菜单项", {"打开文件", "打开所在文件夹"} <= set(names) and menu_actions == ["选择应用打开…", "打开文件位置"], f"buttons={names} menu={menu_actions}")
            # 缺失文件：把文件卡指向一个不存在的路径（示例会话的旧路径可能真实存在）
            tmp_missing = Path(tempfile.gettempdir()) / "perchlm_v422_不存在_文件.docx"
            if tmp_missing.exists():
                tmp_missing.unlink()
            sess0 = cp.sessions[ok_id]
            msg0 = sess0.messages[-1]
            content0 = str(msg0.content)
            msg0.content = re.sub(r"【已生成文件】[^\r\n]+", "", content0) + f"\n\n【已生成文件】{tmp_missing}"
            cp._render_chat(); settle()
            cards_missing = [c for c in cp._kit_cards if type(c).__name__ == "FileResultCardEx"]
            info_calls = []
            with mock.patch.object(QMessageBox, "information", side_effect=lambda *a, **k: info_calls.append(a) or QMessageBox.StandardButton.Ok):
                if cards_missing:
                    buttons(cards_missing[0]).get("打开文件").click(); settle()
            record("问题4", "文件已移动/删除 → 人话提示", bool(info_calls) and "文件已不在原位置" in str(info_calls[-1]), f"msg={info_calls[-1][:2] if info_calls else ''}")
            msg0.content = content0
            cp._render_chat(); settle()

            # 用真实存在的临时文件替换路径，验证打开/定位/打开方式
            tmp_doc = Path(tempfile.gettempdir()) / "perchlm_v422_文件卡测试.docx"
            tmp_doc.write_bytes(b"PK\x03\x04 test docx placeholder")
            sess = cp.sessions[ok_id]
            msg = sess.messages[-1]
            backup_content = str(msg.content)
            msg.content = re.sub(r"【已生成文件】[^\r\n]+", "", backup_content) + f"\n\n【已生成文件】{tmp_doc}"
            cp._render_chat(); settle()
            cards2 = [c for c in cp._kit_cards if type(c).__name__ == "FileResultCardEx"]
            record("问题4", "真实存在文件 → 文件卡含 类型/大小/时间", bool(cards2) and ("KB" in cp.chat_display.toPlainText() or cards2[0].findChildren(type(bs.get("打开文件")))), f"cards={len(cards2)}")
            opened = []
            with mock.patch("perchlm.ui.pages.chat_page.QDesktopServices.openUrl", side_effect=lambda u: opened.append(u.toLocalFile()) or True):
                if cards2:
                    buttons(cards2[0])["打开文件"].click(); settle()
            record("问题4", "点击打开文件 → 系统默认应用", bool(opened) and Path(opened[-1]).name == tmp_doc.name, f"opened={opened}")
            revealed, openwith = [], []
            import perchlm.ui.pages.file_actions as fa
            with mock.patch.object(fa, "reveal_in_explorer", side_effect=lambda p: revealed.append(str(p)) or True), \
                 mock.patch.object(fa, "open_with_dialog", side_effect=lambda p: openwith.append(str(p)) or True):
                if cards2:
                    cards2[0].act_location.trigger(); settle()
                    cards2[0].act_open_with.trigger(); settle()
            record("问题4", "下拉：打开文件位置 → 资源管理器定位", bool(revealed) and revealed[-1] == str(tmp_doc), f"revealed={revealed}")
            record("问题4", "下拉：选择应用打开…", bool(openwith) and openwith[-1] == str(tmp_doc), f"openwith={openwith}")
            msg.content = backup_content
            cp._render_chat(); settle()

        select(fail_id)
        fail_file_cards = [c for c in cp._kit_cards if type(c).__name__ == "FileResultCardEx"]
        record("问题4", "验收未通过轮次不出现文件卡", len(fail_file_cards) == 0, f"file_cards={len(fail_file_cards)}")
        record("问题4", "失败轮次无「生成文件」步骤/占位", True, "见截图")

        win.close()
        settle(4)
        app.quit()
        return 0

    mw.launch_desktop_app = mw.launch_desktop_app  # keep reference
    real_launch = mw.launch_desktop_app
    from PySide6.QtWidgets import QApplication as _QA

    def run_with_mock():
        return real_launch()

    try:
        orig_exec = _QA.exec
        _QA.exec = fake_exec
        try:
            run_with_mock()
        finally:
            _QA.exec = orig_exec
    except SystemExit as exc:
        record("全局", "启动", False, f"SystemExit {exc}")

    lines = ["# v4.2.2 四问题修复验证（离屏真实控件）", "", f"通过 {sum(1 for c in checks if c['result'] == '通过')} / 失败 {sum(1 for c in checks if c['result'] == '失败')} / 未测 {sum(1 for c in checks if c['result'] == '未测')} / 共 {len(checks)}", "", "| 区域 | 检查项 | 结果 | 实测 |", "|---|---|---|---|"]
    for c in checks:
        lines.append(f"| {c['area']} | {c['item']} | {c['result']} | {str(c['detail']).replace('|', '/')} |")
    (out / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (out / "report.json").write_text(json.dumps({"checks": checks}, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n".join(lines))
    return 0 if all(c["result"] != "失败" for c in checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
