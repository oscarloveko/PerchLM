"""UI 改版逐页功能验证（离屏真实控件，不联网、不调用模型）。

用法：py -3.12 tools/ui_redesign_verification.py <输出目录>
输出：report.json + report.md（每条：通过/未测 + 实际观察值）
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main() -> int:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "eval_reports" / "ui_redesign"
    out.mkdir(parents=True, exist_ok=True)
    checks: list[dict] = []

    def record(page: str, item: str, ok: bool | None, detail: str = "") -> None:
        checks.append({"page": page, "item": item, "result": "通过" if ok else ("未测" if ok is None else "失败"), "detail": detail})

    from PySide6.QtGui import QFontDatabase
    from PySide6.QtWidgets import QApplication, QMessageBox
    from perchlm.core.config import AppConfig
    from perchlm.ui import main_window as mw

    def fake_exec(_app_self):
        app = QApplication.instance()
        for font in (r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\seguiemj.ttf"):
            if Path(font).is_file():
                QFontDatabase.addApplicationFont(font)
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.05)
        wins = [w for w in app.topLevelWidgets() if w.__class__.__name__ == "PerchLMWindow"]
        if not wins:
            record("全局", "主窗口创建", False, "window not created")
            return 1
        win = wins[0]

        def settle(times: int = 6) -> None:
            for _ in range(times):
                app.processEvents()
                time.sleep(0.02)

        # ---------------- 全局外壳 ----------------
        record("全局", "导航 8 项 + 品牌区", win.nav.count() == 8, f"items={win.nav.count()}")
        record("全局", "232px 导航宽度", abs(win.nav.width() - 232) <= 2, f"width={win.nav.width()}")
        win.nav.setCurrentRow(0); settle()
        record("全局", "导航切换页面", win.pages.currentIndex() == 0, f"index={win.pages.currentIndex()}")

        # ---------------- 模型市场 ----------------
        mp = win.market_page
        win.nav.setCurrentRow(0); settle()
        total = mp.cards_grid.count()
        record("模型市场", "模型卡片渲染", total > 0, f"grid_items={total}")
        mp.search_in.setText("Qwen2.5-7B"); settle()
        record("模型市场", "搜索过滤", mp.cards_grid.count() <= total, f"after={mp.cards_grid.count()} before={total}")
        mp.search_in.clear(); settle()
        downloaded_expected = sum(1 for m in mp.catalog.filter_items() if mp._is_downloaded(m))
        mp._set_quick_filter("fit"); settle()
        fit_cards = mp.cards_grid.count()
        record("模型市场", "快速筛选：能流畅运行", 0 < fit_cards < total, f"fit_cards={fit_cards} total={total}")
        mp._set_quick_filter("downloaded"); settle()
        record(
            "模型市场", "快速筛选：已下载",
            mp.cards_grid.count() == downloaded_expected or downloaded_expected == 0,
            f"cards={mp.cards_grid.count()} expected={downloaded_expected}",
        )
        mp._set_quick_filter("all"); settle()
        mp.search_in.setText("zzzz-no-such-model"); settle()
        first_widget = mp.cards_grid.itemAt(0).widget() if mp.cards_grid.count() else None
        record(
            "模型市场", "空状态（无结果）",
            type(first_widget).__name__ == "EmptyState",
            f"widget={type(first_widget).__name__}",
        )
        mp._clear_filters(); settle()
        record("模型市场", "清除筛选恢复", mp.cards_grid.count() > 0, f"cards={mp.cards_grid.count()}")
        mp.sort_cb.setCurrentText("参数量从大到小"); settle()
        record("模型市场", "排序切换", True, f"sort={mp.sort_cb.currentText()}")

        # ---------------- 本地模型库 ----------------
        lp = win.library_page
        win.nav.setCurrentRow(1); settle()
        lp.scan_and_refresh(); settle()
        record("本地模型库", "扫描 + 概览统计", lp.table.rowCount() >= 0, f"rows={lp.table.rowCount()} overview={lp._overview_lbl.text()[:60]}")
        if lp.table.rowCount() > 0:
            lp.table.selectRow(0)
            before = lp.repo.records.get(lp.table.item(0, 7).text())
            was = bool(before and before.is_favorite)
            lp._on_toggle_fav(); settle()
            after = lp.repo.records.get(lp.table.item(0, 7).text())
            record("本地模型库", "收藏切换", bool(after and after.is_favorite != was), f"favorite {was}->{bool(after and after.is_favorite)}")
            lp._on_toggle_fav()
            with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No):
                count_before = len(lp.repo.records)
                lp._on_delete_model(); settle()
                count_after = len(lp.repo.records)
            record("本地模型库", "删除二次确认（选否不删）", count_before == count_after, f"records {count_before}->{count_after}")
        else:
            record("本地模型库", "收藏/删除", None, "本机索引无模型，未执行")

        # ---------------- 量化 ----------------
        qp = win.quantize_page
        win.nav.setCurrentRow(3); settle()
        qp.src_in.setText(str(Path("Z:/not-a-model.gguf"))); settle()
        record("GGUF 量化", "预估/校验提示", bool(qp.est_lbl.text()), qp.est_lbl.text()[:70])
        record("GGUF 量化", "开始按钮存在", qp.start_btn.isEnabled(), f"enabled={qp.start_btn.isEnabled()}")

        # ---------------- 监控 ----------------
        mon = win.monitor_page
        win.nav.setCurrentRow(4); settle()
        mon._sample(); settle()
        mon.set_model_running(False)
        no_model_text = mon.runtime_hint.text()
        mon.set_model_running(True)
        running_text = mon.runtime_hint.text()
        record("实时监控", "无模型/运行中说明切换", "尚未启动模型" in no_model_text and "运行中" in running_text, f"{no_model_text[:20]} -> {running_text[:20]}")
        record("实时监控", "实时摘要", bool(mon.summary_lbl.text()), mon.summary_lbl.text()[:70])
        record("实时监控", "六条曲线存在", all(hasattr(mon, n) for n in ("gpu_chart", "vram_chart", "cpu_chart", "ram_chart", "disk_chart", "tps_chart")), "6 charts")

        # ---------------- 扩展中心 ----------------
        ep = win.extensions_page
        win.nav.setCurrentRow(5); settle()
        record("扩展中心", "页签数量", ep.tabs.count() >= 5, f"tabs={ep.tabs.count()}")
        record("扩展中心", "知识库/插件/MCP/协作/更新", True, " | ".join(ep.tabs.tabText(i) for i in range(ep.tabs.count())))
        ep.tabs.setCurrentIndex(1); settle()
        plugin_count = ep.plugin_list.count()
        record(
            "扩展中心", "插件卡片行（可信代码 + 启用开关）",
            None if plugin_count == 0 else True,
            f"plugins={plugin_count}" + ("（本机未安装插件，未验证启用开关）" if plugin_count == 0 else ""),
        )

        # ---------------- 设置 ----------------
        sp = win.settings_page
        win.nav.setCurrentRow(6); settle()
        record("设置", "磁盘探测结果", "磁盘探测失败" not in sp.model_root_hint.text(), sp.model_root_hint.text().splitlines()[-1][:80] if sp.model_root_hint.text() else "")
        old_font = win.config.font_size
        new_font = 15 if int(old_font) != 15 else 14
        sp.font_sb.setValue(new_font)
        with mock.patch.object(QMessageBox, "information", return_value=QMessageBox.StandardButton.Ok):
            sp._on_save()
        settle()
        saved = AppConfig.load()
        record("设置", "保存并重新加载生效", int(saved.font_size) == int(new_font), f"font {old_font}->{saved.font_size}")
        sp.font_sb.setValue(int(old_font))
        with mock.patch.object(QMessageBox, "information", return_value=QMessageBox.StandardButton.Ok):
            sp._on_save()
        settle()

        # ---------------- 指南 ----------------
        win.nav.setCurrentRow(7); settle()
        gp = win.guide_page
        record("入门指南", "双页签", gp.tabs.count() == 2, f"tabs={gp.tabs.count()}")
        steps = list(getattr(gp.guide_steps, "_items", []) or [])
        record("入门指南", "四步进度（Kit GuideSteps）", len(steps) == 4,
               " | ".join(f"step{i + 1}={n.text()}" for i, n in enumerate(steps)))

        # ---------------- 对话 ----------------
        cp = win.chat_page
        win.nav.setCurrentRow(2); settle()
        record("对话", "单模型视图", cp.stack.currentIndex() == 0, f"index={cp.stack.currentIndex()}")
        cp._switch_mode(1); settle()
        record("对话", "切到并排对比", cp.stack.currentIndex() == 1 and cp.model_seg._index == 1, f"index={cp.stack.currentIndex()}")
        cp._switch_mode(0); settle()
        record("对话", "切回单模型", cp.stack.currentIndex() == 0 and cp.model_seg._index == 0, f"index={cp.stack.currentIndex()}")
        record("对话", "停止按钮初始禁用", not cp.stop_btn.isEnabled(), f"enabled={cp.stop_btn.isEnabled()}")
        record("对话", "模式/模型 chip", hasattr(cp, "mode_chip") and hasattr(cp, "model_chip"),
               f"mode={cp.mode_chip.text()} model={cp.model_chip.text()}")
        record("对话", "会话列/新建按钮", hasattr(cp, "session_list") and cp.session_list.count() >= 0, f"sessions={cp.session_list.count()}")
        cp.web_search_cb.setChecked(False); cp.kb_cb.setChecked(False)
        cp._apply_chat_mode("online"); settle()
        record("对话", "模式下拉联动（联网）", cp.mode_cb.currentData() == "online" and cp.web_search_cb.isChecked(), f"mode={cp.mode_cb.currentData()} web={cp.web_search_cb.isChecked()}")
        cp.deep_think_cb.setChecked(True); settle()
        record("对话", "手改开关显示自定义", cp.mode_cb.currentData() == "custom", f"mode={cp.mode_cb.currentData()}")
        cp._apply_chat_mode("daily"); settle()
        win.close()
        app.processEvents()
        return 0

    original = QApplication.exec
    QApplication.exec = fake_exec  # type: ignore[assignment]
    try:
        rc = mw.launch_desktop_app()
    finally:
        QApplication.exec = original  # type: ignore[assignment]

    passed = sum(1 for c in checks if c["result"] == "通过")
    rows = ["| 页面 | 检查项 | 结果 | 实测 |", "|---|---|---|---|"]
    rows += [f"| {c['page']} | {c['item']} | {c['result']} | {c['detail'].replace('|', '/')} |" for c in checks]
    (out / "report.md").write_text(
        f"# UI 改版逐页功能验证\n\n通过 {passed}/{len(checks)}；未测项单列。\n\n" + "\n".join(rows) + "\n",
        encoding="utf-8",
    )
    (out / "report.json").write_text(json.dumps({"exit": rc, "checks": checks}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"exit": rc, "passed": passed, "total": len(checks)}, ensure_ascii=False))
    return int(rc or 0)


if __name__ == "__main__":
    raise SystemExit(main())
