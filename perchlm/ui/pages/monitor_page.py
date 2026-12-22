"""页面 5：实时资源监控（GPU / 显存 / CPU / 内存 / 磁盘读取 / token/s 实时折线图与峰值快照）。"""

from __future__ import annotations

import datetime as dt
import shutil
import subprocess
import time
from collections import deque
from pathlib import Path
from typing import Deque, Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QMessageBox,
    QVBoxLayout,
    QWidget,
)

from perchlm.core.chat import format_inference_metrics
from perchlm.core.subproc import hidden_kwargs
from perchlm.ui.theme import T


class _MiniLineChart(QWidget):
    """零第三方依赖的轻量实时折线图组件：只画网格与折线，标题/数值交给外层 Kit 卡片。"""

    def __init__(self, title: str, unit: str, color: str, max_val: float = 100.0) -> None:
        super().__init__()
        from perchlm.ui import kit_ui as components

        self.title = title
        self.unit = unit
        self.color = QColor(color)
        self.max_val = max_val
        self.history: Deque[float] = deque([0.0] * 60, maxlen=60)
        self.peak: float = 0.0
        self.setMinimumHeight(70)
        # 当前值与峰值用 Kit 文字控件，由卡片把它们和标题排在同一行
        self.value_lbl = components.label(f"0.0 {unit}", kind="Body")
        self.peak_lbl = components.label(f"峰值 0.0 {unit}", kind="Faint")

    def push(self, val: float) -> None:
        self.history.append(val)
        if val > self.peak:
            self.peak = val
        if val > self.max_val:
            self.max_val = val * 1.2
        self._sync_labels()
        self.update()

    def reset_peak(self) -> None:
        """把峰值清零并刷新右上角的 Kit 文字（折线历史保留）。"""
        self.peak = 0.0
        self._sync_labels()
        self.update()

    def _sync_labels(self) -> None:
        cur = self.history[-1] if self.history else 0.0
        self.value_lbl.setText(f"{cur:.1f} {self.unit}")
        self.peak_lbl.setText(f"峰值 {self.peak:.1f} {self.unit}")

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()

        # 网格线：只用 Kit 边框色
        p.setPen(QPen(QColor(T.border_soft), 1, Qt.PenStyle.DashLine))
        for frac in (0.25, 0.5, 0.75):
            y = int(h * frac)
            p.drawLine(0, y, w, y)

        # 折线
        pts = list(self.history)
        if len(pts) >= 2 and self.max_val > 0:
            p.setPen(QPen(self.color, 2))
            top_pad, bot_pad = 8, 6
            chart_h = max(10, h - top_pad - bot_pad)
            step_x = w / (len(pts) - 1)
            for i in range(len(pts) - 1):
                x1 = i * step_x
                x2 = (i + 1) * step_x
                y1 = top_pad + chart_h * (1.0 - min(1.0, pts[i] / self.max_val))
                y2 = top_pad + chart_h * (1.0 - min(1.0, pts[i + 1] / self.max_val))
                p.drawLine(int(x1), int(y1), int(x2), int(y2))


class MonitorPage(QWidget):
    """实时资源监控页面（1 秒刷新）。"""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._last_disk_read: Optional[int] = None
        self._last_token_speed = 0.0
        self._last_token_speed_time = 0.0
        self._last_inference_metrics: dict = {}
        self._has_nvidia_smi = bool(shutil.which("nvidia-smi"))
        self._init_ui()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._sample)
        self._timer.start(1000)

    def _init_ui(self) -> None:
        layout = QVBoxLayout(self)
        from perchlm.ui import kit_ui as components

        layout.setContentsMargins(*components.page_margins())
        layout.setSpacing(14)

        header = components.PageHeader(
            "实时资源监控",
            "每秒采样 CPU / 内存 / 显存 / 磁盘与生成速度，并自动记录峰值。",
        )
        reset_btn = components.button("重置峰值", kind="ghost", icon_name="refresh")
        reset_btn.clicked.connect(self._reset_peaks)
        snap_btn = components.button("导出统计快照", kind="primary", icon_name="download")
        snap_btn.clicked.connect(self._export_snapshot)
        header.add_action(reset_btn)
        header.add_action(snap_btn)
        layout.addWidget(header)

        # ---- 运行状态：无模型时的说明（不要满屏 0 让人误解）----
        state_card = components.Card("运行状态")
        self.runtime_hint = components.label(
            "尚未启动模型：启动推理服务后，速度和占用会实时显示在这里；下面是本机系统资源。",
            kind="Muted",
            wrap=True,
        )
        state_card.add(self.runtime_hint)
        layout.addWidget(state_card)

        # ---- 六条实时曲线：每条一张 Kit 卡（组名 + 当前值/峰值 + 折线）----
        grid = QGridLayout()
        grid.setSpacing(10)
        grid.setContentsMargins(0, 0, 0, 0)

        def add_chart(row: int, col: int, title: str, unit: str, color: str,
                      max_val: float) -> _MiniLineChart:
            """一张曲线卡：SectionTitle 组名 + 当前值/峰值 + Kit 折线区。"""
            chart = _MiniLineChart(title, unit, color, max_val)
            card = components.Card(padding=10)
            head = QHBoxLayout()
            head.setContentsMargins(0, 0, 0, 0)
            head.setSpacing(8)
            head.addWidget(components.label(title, kind="SectionLabel"))
            head.addStretch(1)
            head.addWidget(chart.value_lbl)
            head.addWidget(chart.peak_lbl)
            card.add_layout(head)
            card.add(chart)
            grid.addWidget(card, row, col)
            return chart

        self.gpu_chart = add_chart(0, 0, "GPU 利用率", "%", T.accent, 100.0)
        self.vram_chart = add_chart(0, 1, "显存占用", "GB", T.accent, 12.0)
        self.cpu_chart = add_chart(1, 0, "CPU 利用率", "%", T.text2, 100.0)
        self.ram_chart = add_chart(1, 1, "系统内存占用", "GB", T.warn, 32.0)
        self.disk_chart = add_chart(2, 0, "磁盘读取速度", "MB/s", T.text3, 500.0)
        self.tps_chart = add_chart(2, 1, "推理速度", "tok/s", T.accent, 60.0)
        layout.addLayout(grid, stretch=1)

        # ---- 当前快照：一行文字摘要 ----
        sum_card = components.Card("当前快照")
        self.summary_lbl = components.label("正在采集本机实时监控指标...", kind="Muted", wrap=True)
        sum_card.add(self.summary_lbl)
        layout.addWidget(sum_card)

    def push_token_speed(self, tps: float) -> None:
        self.set_model_running(True)
        self._push_token_speed(tps)

    def set_model_running(self, running: bool) -> None:
        """外部（本地模型库启停）告知是否有模型在跑，用来切换顶部说明。"""
        label = getattr(self, "runtime_hint", None)
        if label is None:
            return
        if running:
            label.setText("模型运行中：生成速度、显存与占用会实时刷新。")
        else:
            label.setText("尚未启动模型：启动推理服务后，速度和占用会实时显示在这里；下面是本机系统资源。")

    def _push_token_speed(self, tps: float) -> None:
        """由对话流式输出回传的近似生成速度，下一次采样时写入折线图。"""
        self._last_token_speed = max(0.0, float(tps))
        self._last_token_speed_time = time.monotonic()

    def push_inference_metrics(self, metrics: object) -> None:
        """接收一轮回答的精确 timings：缓存命中和生成速度。"""
        if not isinstance(metrics, dict) or not metrics:
            return
        self._last_inference_metrics = dict(metrics)
        try:
            tps = float(metrics.get("tokens_per_second") or 0.0)
        except Exception:
            tps = 0.0
        if tps > 0:
            self.push_token_speed(tps)

    def _sample(self) -> None:
        cpu_pct = 0.0
        ram_used_gb = 0.0
        ram_total_gb = 16.0
        disk_mb_s = 0.0
        try:
            import psutil  # type: ignore

            cpu_pct = float(psutil.cpu_percent(interval=None))
            vm = psutil.virtual_memory()
            ram_used_gb = vm.used / (1024 ** 3)
            ram_total_gb = max(1.0, vm.total / (1024 ** 3))
            self.ram_chart.max_val = ram_total_gb
            dio = psutil.disk_io_counters()
            if dio:
                if self._last_disk_read is not None:
                    disk_mb_s = max(0.0, (dio.read_bytes - self._last_disk_read) / (1024 * 1024))
                self._last_disk_read = dio.read_bytes
        except Exception:
            pass

        gpu_pct = 0.0
        vram_used_gb = 0.0
        if self._has_nvidia_smi:
            try:
                out = subprocess.check_output(
                    [
                        "nvidia-smi",
                        "--query-gpu=utilization.gpu,memory.used,memory.total",
                        "--format=csv,noheader,nounits",
                    ],
                    text=True,
                    timeout=1.5,
                    **hidden_kwargs(),
                ).strip().splitlines()[0]
                parts = [float(x.strip()) for x in out.split(",")]
                gpu_pct = parts[0]
                vram_used_gb = parts[1] / 1024.0
                self.vram_chart.max_val = max(1.0, parts[2] / 1024.0)
            except Exception:
                pass

        self.gpu_chart.push(gpu_pct)
        self.vram_chart.push(vram_used_gb)
        self.cpu_chart.push(cpu_pct)
        self.ram_chart.push(ram_used_gb)
        self.disk_chart.push(disk_mb_s)
        if self._last_token_speed_time and time.monotonic() - self._last_token_speed_time <= 2.0:
            self.tps_chart.push(self._last_token_speed)
        else:
            self.tps_chart.push(0.0)

        summary = (
            f"当前快照：GPU {gpu_pct:.0f}% (峰值 {self.gpu_chart.peak:.0f}%)  |  "
            f"显存 {vram_used_gb:.2f} GB (峰值 {self.vram_chart.peak:.2f} GB)  |  "
            f"CPU {cpu_pct:.0f}%  |  内存 {ram_used_gb:.2f}/{ram_total_gb:.1f} GB  |  磁盘读 {disk_mb_s:.1f} MB/s"
        )
        metrics_text = format_inference_metrics(self._last_inference_metrics)
        if metrics_text:
            summary += "\n最近一轮：" + metrics_text
        self.summary_lbl.setText(summary)

    def _reset_peaks(self) -> None:
        for ch in (self.gpu_chart, self.vram_chart, self.cpu_chart, self.ram_chart, self.disk_chart, self.tps_chart):
            ch.reset_peak()

    def _export_snapshot(self) -> None:
        ts = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
        path, _ = QFileDialog.getSaveFileName(self, "导出资源监控快照", f"monitor_snapshot_{ts}.txt", "文本文件 (*.txt)")
        if not path:
            return
        content = (
            f"PerchLM 资源监控统计快照\n"
            f"导出时间：{dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n"
            f"GPU 利用率峰值：{self.gpu_chart.peak:.1f} %\n"
            f"显存占用峰值：{self.vram_chart.peak:.2f} GB\n"
            f"CPU 利用率峰值：{self.cpu_chart.peak:.1f} %\n"
            f"系统内存峰值：{self.ram_chart.peak:.2f} GB\n"
            f"磁盘读取峰值：{self.disk_chart.peak:.1f} MB/s\n"
            f"推理速度峰值：{self.tps_chart.peak:.1f} token/s\n"
        )
        metrics_text = format_inference_metrics(self._last_inference_metrics)
        if metrics_text:
            content += f"最近一轮推理：{metrics_text}\n"
        Path(path).write_text(content, encoding="utf-8")
        QMessageBox.information(self, "导出成功", f"统计快照已保存至：\n{path}")
