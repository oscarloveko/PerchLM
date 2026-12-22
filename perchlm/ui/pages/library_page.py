"""页面 2：本地模型库、标签收藏、离线包导出与推理后端调度面板。"""

from __future__ import annotations

import os
import platform
import subprocess
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QMessageBox,
    QPlainTextEdit,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from perchlm.core.config import AppConfig, DEFAULT_APP_HOME, resolve_backend_path
from perchlm.core.hardware import RecommendationCard
from perchlm.core.inference import (
    BackendType,
    ErrorTranslator,
    InferenceLaunchConfig,
    InferenceScheduler,
    ModelFormat,
    find_mmproj_for_model,
)
from perchlm.core.model_capabilities import build_fallback_chain
from perchlm.core.repository import LocalModelRecord, LocalModelRepository
from perchlm.core.runtime_guard import RuntimeGuard
from perchlm.core.subproc import hidden_kwargs


class LibraryPage(QWidget):
    """本地模型库管理 + 推理后端启停调度 + OpenAI API 服务卡片 + 日志面板。"""

    #: 模型索引变化（扫描完成 / 下载完成 / 删除后），供对话页刷新模型选择器
    models_changed = Signal()

    def __init__(
        self,
        config: AppConfig,
        scheduler: InferenceScheduler,
        get_card: Callable[[], Optional[RecommendationCard]],
        on_api_status_changed: Callable[[str, str], None],
        on_active_model_changed: Optional[Callable[[str], None]] = None,
        parent: Optional[QWidget] = None,
        is_chat_busy: Optional[Callable[[], bool]] = None,
        get_profile: Optional[Callable[[], Any]] = None,
    ) -> None:
        super().__init__(parent)
        self.config = config
        self.scheduler = scheduler
        self.get_card = get_card
        self.on_api_status_changed = on_api_status_changed
        self.on_active_model_changed = on_active_model_changed
        self.is_chat_busy = is_chat_busy
        self.get_profile = get_profile
        self.repo = LocalModelRepository(DEFAULT_APP_HOME / "model_index.json")
        self.advanced_mode = config.advanced_mode
        self._init_ui()
        self.scan_and_refresh()
        self.runtime_guard = RuntimeGuard(
            self.scheduler,
            enabled=bool(getattr(config, "watchdog_enabled", True)),
            max_restarts=int(getattr(config, "watchdog_max_restarts", 3) or 3),
        )

        self._log_timer = QTimer(self)
        self._log_timer.timeout.connect(self._sync_logs)
        self._log_timer.start(1000)
        self._offload_timer = QTimer(self)
        self._offload_timer.setInterval(500)
        self._offload_timer.timeout.connect(self._check_offload_ready)
        self._offload_cfg: Optional[InferenceLaunchConfig] = None
        self._offload_record = None
        self._offload_plan: Dict[str, Any] = {}
        self._offload_steps: List[int] = []
        self._offload_step_index = 0
        self._offload_deadline = 0.0

    def set_advanced_mode(self, enabled: bool) -> None:
        self.advanced_mode = enabled
        self.raw_cmd_lbl.setVisible(enabled)
        self.ngl_row_widget.setVisible(enabled)

    def _init_ui(self) -> None:
        layout = QVBoxLayout(self)
        from perchlm.ui import kit_ui as components

        layout.setContentsMargins(*components.page_margins())
        layout.setSpacing(14)

        def form_row(title: str, desc: Any, control: QWidget, *, wide: bool = False,
                     inline: bool = False) -> QWidget:
            """表单行：左侧 Body 标题 + 一行 Faint 说明，右侧 Kit 输入控件。"""
            row = QWidget()
            h = QHBoxLayout(row)
            h.setContentsMargins(0, 0, 0, 0)
            h.setSpacing(16)
            col = QVBoxLayout()
            col.setContentsMargins(0, 0, 0, 0)
            col.setSpacing(1)
            col.addWidget(components.label(title, kind="Body"))
            if isinstance(desc, str):
                if desc:
                    col.addWidget(components.label(desc, kind="Hint", wrap=True))
            elif desc is not None:
                col.addWidget(desc)
            # 左列限宽：宽屏下说明文字不会被拉成一条长带，控件也不会被推得太远
            left = QWidget()
            left.setLayout(col)
            left.setMaximumWidth(420)
            if inline:
                # 勾选框这类小控件紧跟在说明后，避免被推到隔壁一列的标题旁边
                left.setMinimumWidth(210)
                h.addWidget(left, 0)
                h.addWidget(control, 0, Qt.AlignmentFlag.AlignVCenter)
                h.addStretch(1)
            elif wide:
                h.addWidget(left, 3)
                h.addWidget(control, 5, Qt.AlignmentFlag.AlignVCenter)
            else:
                h.addWidget(left, 3)
                h.addStretch(1)
                h.addWidget(control, 0, Qt.AlignmentFlag.AlignVCenter)
            return row

        def stat_card(caption: str, desc: str) -> tuple[QWidget, Any]:
            """概览小卡：组名 + 大数字 + 一行说明；大数字标签交给调用方刷新。"""
            card = components.Card(padding=14)
            card.add(components.label(caption, kind="SectionLabel"))
            value = components.label("—", kind="PageTitle")
            card.add(value)
            card.add(components.label(desc, kind="Hint", wrap=True))
            return card, value

        # ---- 页眉 ----
        header = components.PageHeader(
            "本地模型库",
            "扫描本机 GGUF 模型，管理收藏与标签，一键启动 llama.cpp 推理服务。",
        )
        export_btn = components.button("导出离线包", kind="ghost", icon_name="box")
        export_btn.clicked.connect(self._on_export_offline)
        tag_btn = components.button("批量打标签", kind="ghost", icon_name="star")
        tag_btn.clicked.connect(self._on_batch_tag)
        import_btn = components.button("手动导入", kind="ghost", icon_name="plus")
        import_btn.clicked.connect(self._on_import_models)
        scan_btn = components.button("扫描刷新", kind="primary", icon_name="refresh")
        scan_btn.clicked.connect(self.scan_and_refresh)
        for widget in (export_btn, tag_btn, import_btn, scan_btn):
            header.add_action(widget)
        layout.addWidget(header)

        # ---- 概览小卡：模型数量 / 占用空间 / 收藏数量 ----
        stats = QHBoxLayout()
        stats.setSpacing(12)
        count_card, self._count_value_lbl = stat_card("本地模型", "索引中已收录的本地模型数量")
        size_card, self._size_value_lbl = stat_card("占用空间", "本地模型文件合计体积")
        fav_card, self._fav_value_lbl = stat_card("收藏模型", "已加星、可一键筛选的模型")
        for card in (count_card, size_card, fav_card):
            stats.addWidget(card, 1)
        layout.addLayout(stats)

        # ---- 模型库位置：概览说明行 + 打开目录 ----
        path_row = QHBoxLayout()
        path_row.setSpacing(8)
        self._overview_lbl = components.label("正在统计本地模型...", kind="Hint", wrap=True)
        path_row.addWidget(self._overview_lbl, 1)
        open_lib_btn = components.button("打开模型目录", kind="ghost", icon_name="folder")
        open_lib_btn.clicked.connect(self._on_open_folder)
        path_row.addWidget(open_lib_btn)
        layout.addLayout(path_row)

        # ---- 模型列表：筛选行 + 表格 + 列表操作（同一张卡片）----
        list_card = components.Card(
            "模型列表",
            "选中的模型可用于启动推理服务、打标签、导出离线包或删除。",
        )
        self.fav_only_cb = QCheckBox()
        self.fav_only_cb.setToolTip("只显示已加星的本地模型")
        self.fav_only_cb.toggled.connect(self._render_table)

        self.tag_filter_cb = QComboBox()
        self.tag_filter_cb.addItem("全部标签")
        self.tag_filter_cb.setMinimumWidth(180)
        self.tag_filter_cb.currentTextChanged.connect(self._render_table)

        filter_row = QHBoxLayout()
        filter_row.setSpacing(24)
        filter_row.addWidget(
            form_row("仅看收藏", "只显示已加星的本地模型", self.fav_only_cb, inline=True), 1
        )
        filter_row.addWidget(
            form_row("标签筛选", "按已打标签过滤模型列表", self.tag_filter_cb), 1
        )
        list_card.add_layout(filter_row)

        # 模型表格
        self.table = QTableWidget(0, 8)
        self.table.setHorizontalHeaderLabels(
            ["收藏", "模型名称", "参数量", "量化", "格式", "大小", "标签", "路径"]
        )
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(7, QHeaderView.ResizeMode.Stretch)
        self.table.setMinimumHeight(150)
        list_card.add(self.table)

        # 列表操作：作用于表格中选中的模型（删除放最右，避免误触）。
        ops = QHBoxLayout()
        ops.setSpacing(8)
        fav_btn = components.button("收藏/取消", kind="ghost", icon_name="star")
        fav_btn.clicked.connect(self._on_toggle_fav)
        complete_btn = components.button("补全/重命名", kind="ghost")
        complete_btn.clicked.connect(self._on_edit_selected)
        open_dir_btn = components.button("打开目录", kind="ghost", icon_name="folder")
        open_dir_btn.clicked.connect(self._on_open_folder)
        copy_path_btn = components.button("复制路径", kind="ghost", icon_name="copy")
        copy_path_btn.clicked.connect(self._on_copy_path)
        del_btn = components.button("删除模型", kind="danger", icon_name="trash")
        del_btn.clicked.connect(self._on_delete_model)
        for widget in (fav_btn, complete_btn, open_dir_btn, copy_path_btn):
            ops.addWidget(widget)
        ops.addStretch(1)
        ops.addWidget(del_btn)
        list_card.add_layout(ops)
        layout.addWidget(list_card, stretch=3)

        # ---- 推理服务：后端选择、启停、状态与日志 ----
        srv_card = components.Card(
            "推理服务",
            "启动后本机提供 OpenAI 兼容接口，供对话与扩展调用；显存不足会自动降层。",
        )
        self.backend_hint_lbl = components.label("", kind="Hint", wrap=True)
        self.backend_cb = QComboBox()
        self.backend_cb.setMinimumWidth(190)
        self._build_backend_options()
        srv_card.add(form_row("推理后端", self.backend_hint_lbl, self.backend_cb))

        run_row = QHBoxLayout()
        run_row.setSpacing(8)
        run_row.addStretch(1)
        stop_btn = components.button("停止服务", kind="ghost", icon_name="stop")
        stop_btn.clicked.connect(self._on_stop_inference)
        start_btn = components.button("一键启动推理服务", kind="primary", icon_name="play")
        start_btn.clicked.connect(self._on_start_inference)
        run_row.addWidget(stop_btn)
        run_row.addWidget(start_btn)
        srv_card.add_layout(run_row)

        srv_card.add(components.label("服务状态", kind="SectionLabel"))
        api_row = QHBoxLayout()
        api_row.setSpacing(8)
        self.api_status_lbl = components.label(
            "推理服务未启动 | 选中上方本地模型并点击“一键启动推理服务”", kind="Body", wrap=True
        )
        copy_api_btn = components.button("复制 OpenAI 接口", kind="ghost", icon_name="copy")
        copy_api_btn.clicked.connect(self._on_copy_api)
        copy_curl_btn = components.button("复制 curl 示例", kind="ghost", icon_name="copy")
        copy_curl_btn.clicked.connect(self._on_copy_curl)
        api_row.addWidget(self.api_status_lbl, 1)
        api_row.addWidget(copy_api_btn)
        api_row.addWidget(copy_curl_btn)
        srv_card.add_layout(api_row)

        # 高级模式：启动命令预览与 -ngl 手动覆盖（默认“自动”，按模型+总显存计算）。
        self.raw_cmd_lbl = components.label(
            "[高级模式] 启动命令预览：等待启动...", kind="Hint", wrap=True
        )
        self.raw_cmd_lbl.setVisible(self.advanced_mode)
        srv_card.add(self.raw_cmd_lbl)

        self.ngl_spin = QSpinBox()
        self.ngl_spin.setRange(-1, 999)
        self.ngl_spin.setValue(-1)
        self.ngl_spin.setSpecialValueText("自动（推荐）")
        self.ngl_spin.setToolTip(
            "自动：按模型实际层数与总显存计算，能全量进显存就全量。\n"
            "手动填写后不再自动调整（全量启动失败也不会自动降层）。"
        )
        self.ngl_spin.setMaximumWidth(190)
        self.ngl_note_lbl = components.label("", kind="Hint", wrap=True)
        ngl_pair = QWidget()
        ngl_row = QHBoxLayout(ngl_pair)
        ngl_row.setContentsMargins(0, 0, 0, 0)
        ngl_row.setSpacing(12)
        ngl_row.addWidget(self.ngl_spin)
        ngl_row.addWidget(self.ngl_note_lbl, 1)
        self.ngl_row_widget = form_row(
            "显存分层（-ngl）",
            "自动：按模型实际层数与总显存计算，能全量进显存就全量。",
            ngl_pair,
            wide=True,
        )
        self.ngl_row_widget.setVisible(self.advanced_mode)
        srv_card.add(self.ngl_row_widget)

        # ---- 运行日志：级别筛选 + 清空/导出（与推理服务并排，腾出纵向空间）----
        log_card = components.Card("运行日志", "按级别过滤后显示最近 200 行推理与系统日志。")
        log_head = QHBoxLayout()
        log_head.setSpacing(8)
        log_head.addWidget(components.label("级别", kind="Muted"))
        log_head.addStretch(1)
        self.log_level_cb = QComboBox()
        self.log_level_cb.addItems(["ALL", "INFO", "WARN", "ERROR"])
        self.log_level_cb.setMinimumWidth(110)
        self.log_level_cb.currentTextChanged.connect(self._sync_logs)
        clear_log_btn = components.button("清空日志", kind="ghost")
        clear_log_btn.clicked.connect(self._clear_logs)
        export_log_btn = components.button("导出日志", kind="ghost", icon_name="download")
        export_log_btn.clicked.connect(self._export_logs)
        log_head.addWidget(self.log_level_cb)
        log_head.addWidget(clear_log_btn)
        log_head.addWidget(export_log_btn)
        log_card.add_layout(log_head)

        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMinimumHeight(96)
        log_card.add(self.log_view)

        # 推理服务卡按内容高度顶对齐，日志卡吃掉剩余纵向空间（避免卡片内文字被拉开）
        bottom = QHBoxLayout()
        bottom.setSpacing(14)
        srv_col = QVBoxLayout()
        srv_col.setContentsMargins(0, 0, 0, 0)
        srv_col.setSpacing(0)
        srv_col.addWidget(srv_card)
        srv_col.addStretch(1)
        bottom.addLayout(srv_col, 1)
        bottom.addWidget(log_card, 1)
        layout.addLayout(bottom, stretch=1)

    def scan_and_refresh(self) -> None:
        stats = self.repo.incremental_scan(Path(self.config.download_dir))
        self._refresh_tag_filter()
        self._render_table()
        self._update_overview(stats)
        self.log_view.appendPlainText(
            f"[INFO] 增量扫描完成：新增 {stats['added']}，更新 {stats['updated']}，跳过 {stats['skipped']}，移除 {stats['removed']}"
        )
        try:
            self.models_changed.emit()
        except Exception:
            pass

    def _update_overview(self, stats: Optional[dict] = None) -> None:
        """概览小卡（数量/占用/收藏）与库位置说明行（全部来自真实索引）。"""
        label = getattr(self, "_overview_lbl", None)
        if label is None:
            return
        try:
            records = list(self.repo.records.values())
            total_gb = sum(r.size_bytes for r in records) / (1024 ** 3)
            favorites = sum(1 for r in records if getattr(r, "is_favorite", False))
            root = str(self.config.download_dir)
            extra = ""
            if stats:
                extra = f" · 本次增量 新增 {stats.get('added', 0)} / 更新 {stats.get('updated', 0)}"
            self._count_value_lbl.setText(f"{len(records)} 个")
            self._size_value_lbl.setText(f"{total_gb:.2f} GB")
            self._fav_value_lbl.setText(f"{favorites} 个")
            label.setText(f"模型库 {root}{extra}")
            label.setToolTip(root)
        except Exception:
            label.setText(f"模型库 {self.config.download_dir}")

    def _refresh_tag_filter(self) -> None:
        cur = self.tag_filter_cb.currentText()
        all_tags = sorted({t for r in self.repo.records.values() for t in r.tags})
        self.tag_filter_cb.blockSignals(True)
        self.tag_filter_cb.clear()
        self.tag_filter_cb.addItem("全部标签")
        self.tag_filter_cb.addItems(all_tags)
        idx = self.tag_filter_cb.findText(cur)
        self.tag_filter_cb.setCurrentIndex(max(0, idx))
        self.tag_filter_cb.blockSignals(False)

    def _render_table(self) -> None:
        tag = self.tag_filter_cb.currentText()
        models = self.repo.filter_models(
            tag=None if tag == "全部标签" else tag,
            favorites_only=self.fav_only_cb.isChecked(),
        )
        self.table.setRowCount(len(models))
        for row, m in enumerate(models):
            size_gb = m.size_bytes / (1024 ** 3)
            vals = [
                "★" if m.is_favorite else "☆",
                m.name + (" [需补全]" if m.needs_manual_completion else ""),
                m.param_size,
                m.quant_type,
                m.model_format,
                f"{size_gb:.2f} GB",
                ", ".join(m.tags),
                m.file_path,
            ]
            for col, text in enumerate(vals):
                item = QTableWidgetItem(text)
                if col == 0:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.table.setItem(row, col, item)

    def _selected_records(self) -> list[LocalModelRecord]:
        rows = sorted({idx.row() for idx in self.table.selectedIndexes()})
        res = []
        for r in rows:
            path_item = self.table.item(r, 7)
            if path_item and path_item.text() in self.repo.records:
                res.append(self.repo.records[path_item.text()])
        return res

    def list_models_for_switcher(self) -> list[tuple[str, str]]:
        """供对话页模型下拉框使用的本地模型列表 (显示名, 文件路径)。"""
        records = list(self.repo.records.values())
        records.sort(key=lambda r: (r.name.lower(), r.quant_type.lower()))
        return [
            (f"{r.name} · {r.param_size} · {r.quant_type}", r.file_path)
            for r in records
        ]

    def start_model_by_path(self, file_path: str) -> tuple[bool, str]:
        """供对话页快速切换模型：停止旧服务并启动指定文件对应的模型。"""
        rec = self.repo.records.get(file_path)
        if rec is None:
            self.scan_and_refresh()
            rec = self.repo.records.get(file_path)
        if rec is None:
            return False, f"本地模型库中未找到该模型：{file_path}"
        return self._launch_record(rec, show_error=False)

    def _on_import_models(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "选择本地模型文件（支持多选）",
            self.config.download_dir,
            "模型文件 (*.gguf *.safetensors *.bin);;所有文件 (*.*)",
        )
        if not files:
            return
        for f in files:
            p = Path(f).resolve()
            st = p.stat()
            param, quant, fmt, inc = self.repo.parse_filename_metadata(p)
            sp = str(p)
            self.repo.records[sp] = LocalModelRecord(
                model_id=f"mdl_{abs(hash(sp)) % 10**8}",
                name=p.stem,
                file_path=sp,
                size_bytes=st.st_size,
                mtime=st.st_mtime,
                param_size=param,
                quant_type=quant,
                model_format=fmt,
                needs_manual_completion=inc,
            )
        self.repo.save()
        self._render_table()
        QMessageBox.information(self, "导入成功", f"已成功导入 {len(files)} 个本地模型并写入增量索引。")

    def _on_batch_tag(self) -> None:
        recs = self._selected_records()
        if not recs:
            QMessageBox.information(self, "提示", "请先在列表中选中一个或多个模型。")
            return
        text, ok = QInputDialog.getText(self, "批量打标签", "输入标签（多个用英文逗号分隔，如 代码,翻译,常用）：")
        if ok and text.strip():
            tags = [t.strip() for t in text.split(",") if t.strip()]
            self.repo.batch_add_tags([r.file_path for r in recs], tags)
            self._refresh_tag_filter()
            self._render_table()

    def _on_toggle_fav(self) -> None:
        recs = self._selected_records()
        if not recs:
            return
        for r in recs:
            r.is_favorite = not r.is_favorite
        self.repo.save()
        self._render_table()

    def _on_edit_selected(self) -> None:
        recs = self._selected_records()
        if not recs:
            return
        r = recs[0]
        new_name, ok = QInputDialog.getText(self, "重命名/补全模型", "模型显示名称：", text=r.name)
        if ok and new_name.strip():
            r.name = new_name.strip()
        new_param, ok2 = QInputDialog.getText(self, "补全参数量", "参数量（如 7B / 14B）：", text=r.param_size)
        if ok2 and new_param.strip():
            r.param_size = new_param.strip()
        new_quant, ok3 = QInputDialog.getText(self, "补全量化等级", "量化类型（如 Q4_K_M）：", text=r.quant_type)
        if ok3 and new_quant.strip():
            r.quant_type = new_quant.strip()
        r.needs_manual_completion = False
        self.repo.save()
        self._render_table()

    def _on_open_folder(self) -> None:
        recs = self._selected_records()
        if not recs:
            return
        folder = str(Path(recs[0].file_path).parent)
        if platform.system() == "Windows":
            os.startfile(folder)  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", folder], **hidden_kwargs())

    def _on_copy_path(self) -> None:
        recs = self._selected_records()
        if recs:
            QGuiApplication.clipboard().setText(recs[0].file_path)
            QMessageBox.information(self, "已复制", f"模型路径已复制到剪贴板：\n{recs[0].file_path}")

    def _on_delete_model(self) -> None:
        recs = self._selected_records()
        if not recs:
            return
        r = recs[0]
        ans = QMessageBox.question(
            self,
            "二次确认删除",
            f"确定要删除本地模型「{r.name}」吗？\n\n路径：{r.file_path}\n（将从索引移除并删除磁盘文件）",
        )
        if ans == QMessageBox.StandardButton.Yes:
            active = self.scheduler.active_config
            if active is not None and str(active.model_path) == r.file_path:
                if self.is_chat_busy is not None and self.is_chat_busy():
                    QMessageBox.information(
                        self,
                        "正在对话",
                        "这个模型正在用于当前对话，请先停止生成或等回答完成后再删除。",
                    )
                    return
                # 正在被 llama-server 占用的模型文件先释放进程，否则 Windows 下删不掉
                self._on_stop_inference()
            try:
                Path(r.file_path).unlink(missing_ok=True)
            except OSError:
                pass
            self.repo.records.pop(r.file_path, None)
            self.repo.save()
            self._render_table()

    def _on_export_offline(self) -> None:
        recs = self._selected_records()
        if not recs:
            QMessageBox.information(self, "提示", "请先选中一个要导出的本地模型。")
            return
        r = recs[0]
        backend_exe = resolve_backend_path(self.config.llama_server_path)
        if not backend_exe.exists():
            picked, _ = QFileDialog.getOpenFileName(
                self, "选择要一起打包的后端程序（如 llama-server.exe）", "", "可执行文件 (*.exe);;所有文件 (*.*)"
            )
            if not picked:
                return
            backend_exe = Path(picked)
        out_zip, _ = QFileDialog.getSaveFileName(
            self, "保存离线模型包", f"{r.name}_离线包.zip", "ZIP 压缩包 (*.zip)"
        )
        if not out_zip:
            return
        try:
            res = self.repo.export_offline_bundle(Path(r.file_path), backend_exe, Path(out_zip))
            QMessageBox.information(self, "导出成功", f"离线模型包已生成（含一键启动脚本）：\n{res}")
        except Exception as exc:
            QMessageBox.critical(self, "导出失败", str(exc))

    def _backend_status(self, backend: BackendType) -> tuple[bool, str]:
        if backend == BackendType.LLAMA_CPP:
            path = resolve_backend_path(self.config.llama_server_path)
            missing = "内置 llama-server.exe 未找到"
        elif backend == BackendType.VLLM:
            path = resolve_backend_path(self.config.vllm_path)
            missing = "未检测到 vLLM 可执行程序（当前只内置 llama.cpp）"
        elif backend == BackendType.OLLAMA:
            path = resolve_backend_path(self.config.ollama_path)
            missing = "未检测到 Ollama 可执行程序"
            # Ollama 服务已在运行（如桌面版）时，即使 PATH 里没有 ollama.exe 也可用。
            try:
                from perchlm.core.model_capabilities import OllamaAdapter

                ok_health, _ = OllamaAdapter(
                    getattr(self.config, "ollama_base_url", "http://127.0.0.1:11434"),
                    timeout=0.5,
                ).health()
                if ok_health:
                    return True, ""
            except Exception:
                pass
        else:
            if not (self.config.custom_backend_path or "").strip():
                return False, "自定义后端未配置路径，请到「系统与代理设置」填写"
            path = resolve_backend_path(self.config.custom_backend_path)
            missing = "自定义后端路径不是可执行文件"
        if not path.is_file():
            return False, f"{missing}：{path}"
        return True, ""

    def _build_backend_options(self) -> None:
        previous = self.backend_cb.currentData() if self.backend_cb.count() else None
        model = QStandardItemModel(self.backend_cb)
        unavailable = []
        for backend in BackendType:
            ok, reason = self._backend_status(backend)
            item = QStandardItem(backend.value if ok else f"{backend.value}（未配置）")
            item.setData(backend.value, Qt.ItemDataRole.UserRole)
            if not ok:
                flags = item.flags()
                flags &= ~Qt.ItemFlag.ItemIsEnabled
                flags &= ~Qt.ItemFlag.ItemIsSelectable
                item.setFlags(flags)
                item.setToolTip(reason)
                unavailable.append(backend.value)
            model.appendRow(item)
        self.backend_cb.setModel(model)
        # 默认选 llama.cpp；如果有可用的旧选择则尽量保留。
        target = str(previous) if previous else BackendType.LLAMA_CPP.value
        idx = self.backend_cb.findData(target, Qt.ItemDataRole.UserRole)
        if idx < 0:
            idx = self.backend_cb.findData(BackendType.LLAMA_CPP.value, Qt.ItemDataRole.UserRole)
        self.backend_cb.setCurrentIndex(max(0, idx))
        if unavailable:
            self.backend_hint_lbl.setText("灰色项不可用（未安装/未配置）；GGUF 请选择 llama.cpp")
            self.backend_hint_lbl.setToolTip("不可用：" + "、".join(unavailable))
        else:
            self.backend_hint_lbl.setText("")

    def refresh_backends(self) -> None:
        self._build_backend_options()

    def _remember_runtime_budget(self, cfg: InferenceLaunchConfig) -> None:
        """把实际启动的上下文/提示词/输出预算记到共享 config，供对话页/扩展页按它取小。"""
        try:
            self.config.runtime_context_size = int(cfg.context_size or 0)
            self.config.runtime_prompt_budget = int(cfg.prompt_char_budget or 0)
            self.config.runtime_max_output_tokens = int(cfg.max_output_tokens or 0)
            self.config.runtime_gpu_layers = int(cfg.gpu_layers)
            self.config.runtime_offload_backend = str(cfg.offload_backend or "")
            self.config.runtime_gpu_layers_total = int((cfg.offload_plan or {}).get("total_layers") or 0)
        except Exception:
            pass

    def _clear_runtime_budget(self) -> None:
        for attr in (
            "runtime_context_size", "runtime_prompt_budget", "runtime_max_output_tokens",
            "runtime_gpu_layers", "runtime_offload_backend", "runtime_gpu_layers_total",
        ):
            try:
                setattr(self.config, attr, 0)
            except Exception:
                pass

    # ------------------------------------------------ GPU offload（-ngl）人话提示与自动降层
    def _current_profile(self):
        try:
            return self.get_profile() if callable(self.get_profile) else None
        except Exception:
            return None

    def _show_offload_plan(self, cfg: InferenceLaunchConfig) -> None:
        plan = cfg.offload_plan or {}
        if not hasattr(self, "ngl_note_lbl"):
            return
        if not plan:
            self.ngl_note_lbl.setText(f"-ngl={cfg.gpu_layers}（未获取到硬件信息，使用默认值）")
            return
        total = int(plan.get("total_layers") or 0)
        ngl = int(cfg.gpu_layers)
        if plan.get("mode") == "manual":
            text = f"手动指定 {ngl} 层（共 {total} 层，不会自动降层）。"
        elif total and ngl >= total:
            text = f"全部 {total} 层放进显卡（全量加速）。" + ("层数为估算。" if plan.get("layers_estimated") else "")
        elif ngl <= 0:
            text = f"用内存/CPU 运行（0/{total} 层在显卡），速度会变慢。"
        else:
            text = f"{ngl}/{total} 层在显卡，其余用内存（速度会变慢）。"
        self.ngl_note_lbl.setText(text)
        self.ngl_note_lbl.setToolTip(str(plan.get("reason") or ""))
        if hasattr(self, "ngl_spin") and plan.get("mode") != "manual":
            self.ngl_spin.blockSignals(True)
            self.ngl_spin.setValue(-1)
            self.ngl_spin.blockSignals(False)

    def _begin_offload_watch(self, cfg: InferenceLaunchConfig, record) -> None:
        """启动后确认模型真的加载成功；失败按阶梯自动降层重试（人话提示）。"""
        plan = cfg.offload_plan or {}
        total = int(plan.get("total_layers") or 0)
        manual = plan.get("mode") == "manual" or cfg.manual_gpu_layers is not None
        steps = [int(cfg.gpu_layers)] if manual else list(plan.get("ladder") or [int(cfg.gpu_layers)])
        if not steps:
            steps = [int(cfg.gpu_layers)]
        self._offload_cfg = cfg
        self._offload_record = record
        self._offload_plan = plan
        self._offload_steps = steps
        self._offload_step_index = 0
        self._offload_deadline = time.monotonic() + 90.0
        self._offload_timer.start()

    def _offload_health_ok(self) -> bool:
        info = self.scheduler.get_openai_endpoint_info()
        base = str(info.get("base_url") or "").rstrip("/")
        if not base:
            return False
        try:
            req = urllib.request.Request(
                f"{base}/models",
                headers={"Authorization": f"Bearer {info.get('api_key', '')}"},
            )
            with urllib.request.urlopen(req, timeout=1.5) as resp:
                return int(getattr(resp, "status", 200)) == 200
        except Exception:
            return False

    def _check_offload_ready(self) -> None:
        cfg = self._offload_cfg
        if cfg is None:
            self._offload_timer.stop()
            return
        if self.scheduler.is_running() and self._offload_health_ok():
            self._offload_timer.stop()
            total = int(self._offload_plan.get("total_layers") or 0)
            ngl = int(cfg.gpu_layers)
            if total and ngl >= total:
                msg = f"模型已就绪：全部 {total} 层在显卡上运行。"
            elif ngl <= 0:
                msg = "模型已就绪：使用 CPU 运行（速度较慢）。"
            else:
                msg = f"模型已就绪：{ngl}/{total} 层在显卡，其余使用内存（速度会变慢）。"
            self.api_status_lbl.setText(msg)
            return
        if not self.scheduler.is_running():
            self._offload_fail("模型加载失败，多半是显存不足")
        elif time.monotonic() > self._offload_deadline:
            self._offload_fail("模型加载超时")

    def _offload_fail(self, why: str) -> None:
        self._offload_timer.stop()
        cfg = self._offload_cfg
        if cfg is None:
            return
        total = int(self._offload_plan.get("total_layers") or 0)
        prev = int(cfg.gpu_layers)
        next_index = self._offload_step_index + 1
        if next_index >= len(self._offload_steps):
            self.api_status_lbl.setText("显存不足，已尝试全部降层方案仍无法启动；可降低上下文或换更小模型。")
            self._offload_cfg = None
            self._sync_logs()
            return
        self._offload_step_index = next_index
        step = int(self._offload_steps[next_index])
        try:
            self.scheduler.stop()
        except Exception:
            pass
        cfg.manual_gpu_layers = step
        cfg.gpu_layers = step
        cfg.offload_backend = "CPU" if step == 0 else (cfg.offload_backend or "GPU")
        # 每次降层单独保留日志，便于事后核对真实占用（不覆盖第一次失败的 OOM 日志）。
        if cfg.log_file:
            base = Path(cfg.log_file)
            cfg.log_file = base.with_name(f"{base.stem}-ngl{step}{base.suffix}")
        if step == 0:
            human = f"{why}，已自动改为 CPU 运行，速度会明显变慢，但不会崩溃。"
        elif total:
            human = (
                f"{why}，已自动把显卡层数从 {prev} 层降到 {step} 层（共 {total} 层），"
                "部分使用内存，速度会变慢。"
            )
        else:
            human = f"{why}，已自动把显卡层数从 {prev} 降到 {step}，速度会变慢。"
        self.api_status_lbl.setText(human)
        if hasattr(self, "ngl_note_lbl"):
            self.ngl_note_lbl.setText(human)
        errors = self.scheduler.start(cfg)
        if errors:
            self._offload_fail(errors[0])
            return
        self.raw_cmd_lbl.setText("[高级模式] 启动命令预览：" + " ".join(self.scheduler.build_command(cfg)))
        self._offload_deadline = time.monotonic() + 90.0
        self._offload_timer.start()

    def _on_start_inference(self) -> None:
        recs = self._selected_records()
        if not recs:
            QMessageBox.information(self, "提示", "请先在模型列表中选中一个本地模型。")
            return
        self._launch_record(recs[0], show_error=True)

    def _launch_record(self, r: LocalModelRecord, show_error: bool) -> tuple[bool, str]:
        backend_value = self.backend_cb.currentData() or self.backend_cb.currentText()
        backend = BackendType(str(backend_value))
        exe_map = {
            BackendType.LLAMA_CPP: resolve_backend_path(self.config.llama_server_path),
            BackendType.OLLAMA: resolve_backend_path(self.config.ollama_path),
            BackendType.VLLM: resolve_backend_path(self.config.vllm_path),
            BackendType.CUSTOM: resolve_backend_path(self.config.custom_backend_path),
        }
        fmt_enum = ModelFormat(r.model_format) if r.model_format in {f.value for f in ModelFormat} else ModelFormat.UNKNOWN
        cfg = InferenceLaunchConfig(
            backend=backend,
            backend_executable=Path(exe_map.get(backend, "")),
            model_path=Path(r.file_path),
            model_format=fmt_enum,
            host=self.config.default_host,
            port=self.config.default_port,
            api_key=self.config.api_key,
            mmproj_path=find_mmproj_for_model(Path(r.file_path)),
            log_file=DEFAULT_APP_HOME / "logs" / "llama-server-last.log",
            manual_gpu_layers=(self.ngl_spin.value() if hasattr(self, "ngl_spin") and self.ngl_spin.value() >= 0 else None),
        )
        card = self.get_card()
        if card:
            cfg = self.scheduler.apply_hardware_recommendation(
                cfg, card, profile=self._current_profile(),
            )
        self._show_offload_plan(cfg)

        active = self.scheduler.active_config
        if active is not None and self.is_chat_busy is not None and self.is_chat_busy():
            msg = "当前有对话正在生成，请先停止生成或等回答完成后再启动/切换模型。"
            if show_error:
                QMessageBox.information(self, "正在对话", msg)
            return False, msg
        if (
            active is not None
            and self.scheduler.is_running()
            and active.backend == backend
            and str(active.model_path) == r.file_path
            and str(active.backend_executable) == str(cfg.backend_executable)
            and active.host == cfg.host
            and active.port == cfg.port
            and active.api_key == cfg.api_key
            and active.context_size == cfg.context_size
            and active.gpu_layers == cfg.gpu_layers
            and active.threads == cfg.threads
            and active.mmproj_path == cfg.mmproj_path
        ):
            self._remember_runtime_budget(active)
            if self.on_active_model_changed:
                self.on_active_model_changed(r.file_path)
            return True, ""

        if active is not None:
            # 切换模型：先优雅停止当前服务，释放端口后再启动新模型
            self.scheduler.stop()
            self.api_status_lbl.setText("推理服务已停止（正在切换模型）")

        self.raw_cmd_lbl.setText("[高级模式] 启动命令预览：" + " ".join(self.scheduler.build_command(cfg)))
        errors = self.scheduler.start(cfg)
        if errors:
            # 主模型启动失败：按配置顺序尝试本机已存在的备用模型（不下载、不联网）。
            if self._try_fallback_after_failure(r.file_path, backend, cfg):
                return True, ""
            raw = "\n".join(errors)
            tr = ErrorTranslator.translate(raw)
            steps = "\n".join(f"• {s}" for s in tr.troubleshooting_steps)
            message = f"{raw}\n\n排查建议：\n{steps}"
            self.api_status_lbl.setText("推理服务启动失败（详见错误提示）")
            self._clear_runtime_budget()
            if self.on_active_model_changed:
                self.on_active_model_changed("")
            if show_error:
                QMessageBox.warning(
                    self,
                    f"启动前预检未通过 — {tr.friendly_title}",
                    message,
                )
            self._sync_logs()
            return False, message

        ep = self.scheduler.get_openai_endpoint_info()
        self.api_status_lbl.setText(
            f"运行中：{r.name} ({backend.value}) | OpenAI API: {ep['base_url']} | Key: {ep['api_key']}"
        )
        self.on_api_status_changed(ep["base_url"], ep["api_key"])
        self._remember_runtime_budget(cfg)
        if self.on_active_model_changed:
            self.on_active_model_changed(r.file_path)
        self._begin_offload_watch(cfg, r)
        if hasattr(self, "runtime_guard"):
            self.runtime_guard.reset()
        self._sync_logs()
        return True, ""

    def _try_fallback_after_failure(self, failed_path: str, backend: BackendType, failed_cfg: InferenceLaunchConfig) -> bool:
        """主模型启动失败时，切到配置里的备用本地模型；找不到/也失败则返回 False。"""
        candidates = list(getattr(self.config, "fallback_model_paths", []) or [])
        chain = build_fallback_chain(failed_path, candidates)
        for fallback_path in chain:
            path = Path(fallback_path)
            fmt_enum = ModelFormat.GGUF if path.suffix.lower() in (".gguf", ".ggml") else ModelFormat.UNKNOWN
            cfg = InferenceLaunchConfig(
                backend=backend,
                backend_executable=failed_cfg.backend_executable,
                model_path=path,
                model_format=fmt_enum,
                host=failed_cfg.host,
                port=self.config.default_port,
                api_key=failed_cfg.api_key,
                mmproj_path=find_mmproj_for_model(path),
                log_file=DEFAULT_APP_HOME / "logs" / "llama-server-last.log",
            )
            card = self.get_card()
            if card:
                cfg = self.scheduler.apply_hardware_recommendation(
                    cfg, card, profile=self._current_profile(),
                )
            try:
                errors = self.scheduler.start(cfg)
            except Exception as exc:  # noqa: BLE001
                errors = [str(exc)]
            if errors:
                continue
            ep = self.scheduler.get_openai_endpoint_info()
            self.api_status_lbl.setText(
                f"主模型启动失败，已自动切换备用模型：{path.name} ({backend.value}) | "
                f"OpenAI API: {ep['base_url']} | Key: {ep['api_key']}"
            )
            self.raw_cmd_lbl.setText(
                "[高级模式] 启动命令预览：" + " ".join(self.scheduler.build_command(cfg))
            )
            self.on_api_status_changed(ep["base_url"], ep["api_key"])
            self._remember_runtime_budget(cfg)
            if self.on_active_model_changed:
                self.on_active_model_changed(str(path))
            self._begin_offload_watch(cfg, path)
            if hasattr(self, "runtime_guard"):
                self.runtime_guard.reset()
            self._sync_logs()
            return True
        return False

    def _on_stop_inference(self) -> None:
        if self.is_chat_busy is not None and self.is_chat_busy():
            QMessageBox.information(
                self,
                "正在对话",
                "当前有对话正在生成，请先停止生成或等回答完成，再停止推理服务。",
            )
            return
        self.scheduler.stop()
        self._clear_runtime_budget()
        if hasattr(self, "runtime_guard"):
            self.runtime_guard.reset()
        self.api_status_lbl.setText("推理服务已优雅停止（无后台残留进程）")
        self.on_api_status_changed("", "")
        if self.on_active_model_changed:
            self.on_active_model_changed("")
        self._sync_logs()

    def _on_copy_api(self) -> None:
        ep = self.scheduler.get_openai_endpoint_info()
        url = ep.get("base_url") or f"http://{self.config.default_host}:{self.config.default_port}/v1"
        QGuiApplication.clipboard().setText(url)
        QMessageBox.information(self, "已复制", f"OpenAI 兼容接口地址已复制：\n{url}")

    def _on_copy_curl(self) -> None:
        ep = self.scheduler.get_openai_endpoint_info()
        curl = ep.get("curl_example") or (
            f'curl http://{self.config.default_host}:{self.config.default_port}/v1/chat/completions '
            f'-H "Authorization: Bearer {self.config.api_key}" -H "Content-Type: application/json" '
            f'-d \'{{"model":"local","messages":[{{"role":"user","content":"你好"}}]}}\''
        )
        QGuiApplication.clipboard().setText(curl)
        QMessageBox.information(self, "已复制", "curl 调用示例已复制到剪贴板。")

    def _sync_logs(self) -> None:
        # 运行时守护：每秒钟检查一次进程是否意外退出 / 健康检查失败，按上限自动重启。
        guard = getattr(self, "runtime_guard", None)
        if guard is not None:
            try:
                events = guard.poll()
            except Exception:
                events = []
            for event in events:
                kind = str(event.get("type") or "")
                if kind == "restarted":
                    ep = self.scheduler.get_openai_endpoint_info()
                    self.api_status_lbl.setText(
                        f"推理服务异常（{event.get('reason', '')}），已自动重启（第 {event.get('restart')} 次）"
                        + (f" | OpenAI API: {ep['base_url']}" if ep else "")
                    )
                    if ep:
                        self.on_api_status_changed(ep.get("base_url", ""), ep.get("api_key", ""))
                elif kind == "gave_up":
                    self.api_status_lbl.setText(
                        f"推理服务异常：{event.get('reason', '')}；自动重启已达上限"
                        f"（{event.get('restarts', guard.restart_count)} 次），请手动重新启动。"
                    )
                    self.on_api_status_changed("", "")
                    if self.on_active_model_changed:
                        self.on_active_model_changed("")
        lvl = self.log_level_cb.currentText()
        lines = [
            f"[{e.level.value}] {e.message}"
            for e in self.scheduler.logs
            if lvl == "ALL" or e.level.value == lvl
        ]
        if lines:
            self.log_view.setPlainText("\n".join(lines[-200:]))

    def _clear_logs(self) -> None:
        self.scheduler.logs.clear()
        self.log_view.clear()

    def _export_logs(self) -> None:
        p, _ = QFileDialog.getSaveFileName(self, "导出推理日志", "perchlm_inference.log", "日志文件 (*.log *.txt)")
        if p:
            Path(p).write_text(self.log_view.toPlainText(), encoding="utf-8")
            QMessageBox.information(self, "已导出", f"日志已保存至：{p}")
