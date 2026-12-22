"""页面 4：GGUF 可视化量化转换（4.2 节）。"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any, Callable, Optional

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QVBoxLayout,
    QWidget,
)

from perchlm.core.config import AppConfig, resolve_backend_path
from perchlm.core.hardware import HardwareProfile
from perchlm.core.subproc import hidden_kwargs


# 各量化等级相对 FP16 原始体积的预估比例
QUANT_RATIO: dict[str, tuple[float, str]] = {
    "Q2_K": (0.20, "极低体积，适合超低显存测试（精度损失较明显）"),
    "Q3_K_M": (0.26, "轻量紧凑，适合 4GB 显存或核显设备"),
    "Q4_K_M": (0.32, "综合性价比最高，绝大多数用户的首选量化"),
    "Q5_K_M": (0.38, "高精度与体积平衡，适合 8GB–16GB 显存"),
    "Q6_K": (0.45, "接近无损精度，适合 16GB–24GB 显存"),
    "Q8_0": (0.55, "最高 8-bit 精度，几乎无损"),
}


class _QuantizeWorker(QThread):
    log_sig = Signal(str)
    done_sig = Signal(bool, str)

    def __init__(self, exe_path: str, src_path: str, out_path: str, quant_type: str) -> None:
        super().__init__()
        self.exe_path = exe_path
        self.src_path = src_path
        self.out_path = out_path
        self.quant_type = quant_type

    def run(self) -> None:
        cmd = [self.exe_path, self.src_path, self.out_path, self.quant_type]
        self.log_sig.emit(f"[INFO] 执行量化命令：{' '.join(cmd)}")
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                errors="ignore",
                **hidden_kwargs(),
            )
            assert proc.stdout is not None
            for line in proc.stdout:
                self.log_sig.emit(line.rstrip())
            rc = proc.wait()
            if rc == 0 and Path(self.out_path).exists():
                self.done_sig.emit(True, self.out_path)
            else:
                self.done_sig.emit(False, f"量化进程异常退出（返回码 {rc}）")
        except Exception as exc:
            self.done_sig.emit(False, str(exc))


class QuantizePage(QWidget):
    """GGUF 可视化量化转换页面。"""

    def __init__(
        self,
        config: AppConfig,
        get_profile: Callable[[], Optional[HardwareProfile]],
        on_quantize_completed: Callable[[], None],
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.config = config
        self.get_profile = get_profile
        self.on_quantize_completed = on_quantize_completed
        self._worker: Optional[_QuantizeWorker] = None
        self._init_ui()

    def _init_ui(self) -> None:
        layout = QVBoxLayout(self)
        from perchlm.ui import kit_ui as components

        layout.setContentsMargins(*components.page_margins())
        layout.setSpacing(14)

        def form_row(title: str, desc: str, control: QWidget, *, wide: bool = False) -> QWidget:
            """表单行：左侧 Body 标题 + 一行 Faint 说明，右侧 Kit 输入控件。"""
            row = QWidget()
            h = QHBoxLayout(row)
            h.setContentsMargins(0, 0, 0, 0)
            h.setSpacing(16)
            col = QVBoxLayout()
            col.setContentsMargins(0, 0, 0, 0)
            col.setSpacing(1)
            col.addWidget(components.label(title, kind="Body"))
            if desc:
                col.addWidget(components.label(desc, kind="Hint", wrap=True))
            # 左列限宽：宽屏下说明文字不会被拉成一条长带，控件也不会被推得太远
            left = QWidget()
            left.setLayout(col)
            left.setMaximumWidth(420)
            h.addWidget(left, 3)
            if wide:
                h.addWidget(control, 5, Qt.AlignmentFlag.AlignVCenter)
            else:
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

        header = components.PageHeader(
            "GGUF 量化转换",
            "把高精度模型压到 4bit/5bit 等量化档，换更小的体积与更低的显存占用。",
        )
        self.start_btn = components.button("开始转换", kind="primary", icon_name="convert")
        self.start_btn.clicked.connect(self._on_start)
        header.add_action(self.start_btn)
        layout.addWidget(header)

        # ---- 概览小卡：原始体积 / 预估输出 / 目标预设 ----
        stats = QHBoxLayout()
        stats.setSpacing(12)
        src_card, self._src_value_lbl = stat_card("原始模型", "已选文件的实际体积")
        est_card, self._est_value_lbl = stat_card("预估输出", "按当前量化档位估算的体积")
        quant_card, self._quant_value_lbl = stat_card("目标预设", "体积与精度的平衡点")
        self._quant_value_lbl.setText("Q4_K_M")
        for card_widget in (src_card, est_card, quant_card):
            stats.addWidget(card_widget, 1)
        layout.addLayout(stats)

        # ---- 转换设置：源文件、输出目录、量化档位与体积校验 ----
        card = components.Card(
            "转换设置",
            "选择原始文件、输出目录与量化档位；体积预估与磁盘/内存校验显示在最后一行。",
        )

        self.src_in = QLineEdit()
        self.src_in.setPlaceholderText("选择 FP16/BF16 GGUF 或原始模型文件...")
        self.src_in.textChanged.connect(self._update_estimate)
        src_btn = components.button("浏览文件", kind="ghost", icon_name="folder")
        src_btn.clicked.connect(self._pick_source)
        src_pair = QWidget()
        src_row = QHBoxLayout(src_pair)
        src_row.setContentsMargins(0, 0, 0, 0)
        src_row.setSpacing(8)
        src_row.addWidget(self.src_in, 1)
        src_row.addWidget(src_btn)
        card.add(form_row("原始模型文件", "支持 FP16/BF16 GGUF 与原始权重文件", src_pair, wide=True))

        self.out_dir_in = QLineEdit(self.config.download_dir)
        out_btn = components.button("选择目录", kind="ghost", icon_name="folder")
        out_btn.clicked.connect(self._pick_out_dir)
        out_pair = QWidget()
        out_row = QHBoxLayout(out_pair)
        out_row.setContentsMargins(0, 0, 0, 0)
        out_row.setSpacing(8)
        out_row.addWidget(self.out_dir_in, 1)
        out_row.addWidget(out_btn)
        card.add(form_row("输出保存目录", "量化后的 GGUF 默认保存到模型库目录", out_pair, wide=True))

        self.quant_cb = QComboBox()
        self.quant_cb.addItems(list(QUANT_RATIO.keys()))
        self.quant_cb.setCurrentText("Q4_K_M")
        self.quant_cb.setMinimumWidth(190)
        self.quant_cb.currentTextChanged.connect(self._update_estimate)
        card.add(form_row("目标量化预设", "Q4_K_M 是绝大多数用户的首选", self.quant_cb))

        self.est_lbl = components.label(
            "请选择原始模型文件以预估输出体积并校验内存/磁盘空间。", kind="Hint", wrap=True
        )
        card.add(form_row("预估体积与校验", "估算结果与磁盘/内存校验", self.est_lbl, wide=True))
        layout.addWidget(card)

        # ---- 转换进度 + 日志（同一张卡：进度在上，输出在下）----
        log_card = components.Card(
            "转换进度与日志", "转换过程中进度条会持续滚动，完成后自动加入本地模型库。"
        )
        prog_row = QHBoxLayout()
        prog_row.setContentsMargins(0, 0, 0, 0)
        prog_row.setSpacing(12)
        prog_row.addWidget(components.label("进度", kind="Muted"))
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        prog_row.addWidget(self.progress, 1)
        log_card.add_layout(prog_row)

        self.log_box = QPlainTextEdit()
        self.log_box.setReadOnly(True)
        self.log_box.setMinimumHeight(60)
        log_card.add(self.log_box)
        layout.addWidget(log_card, stretch=1)

    def _pick_source(self) -> None:
        f, _ = QFileDialog.getOpenFileName(
            self, "选择原始模型文件", self.config.download_dir, "GGUF/权重文件 (*.gguf *.bin *.safetensors);;所有文件 (*.*)"
        )
        if f:
            self.src_in.setText(f)

    def _pick_out_dir(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "选择输出目录", self.out_dir_in.text())
        if d:
            self.out_dir_in.setText(d)

    def _update_estimate(self) -> None:
        q = self.quant_cb.currentText()
        ratio, desc = QUANT_RATIO[q]
        self._quant_value_lbl.setText(q)
        p = Path(self.src_in.text().strip())
        if p.is_file():
            src_gb = p.stat().st_size / (1024 ** 3)
            est_gb = max(0.05, src_gb * ratio)
            self._src_value_lbl.setText(f"{src_gb:.2f} GB")
            self._est_value_lbl.setText(f"{est_gb:.2f} GB")
            self.est_lbl.setText(f"预估输出体积：约 {est_gb:.2f} GB（{q}：{desc}）")
        else:
            self._src_value_lbl.setText("—")
            self._est_value_lbl.setText("—")
            self.est_lbl.setText(f"{q} 说明：{desc}")

    def _on_start(self) -> None:
        src = Path(self.src_in.text().strip())
        out_dir = Path(self.out_dir_in.text().strip())
        if not src.is_file():
            QMessageBox.warning(self, "提示", "请先选择有效的原始模型文件。")
            return
        exe = resolve_backend_path(self.config.llama_quantize_path)
        if not exe.exists():
            QMessageBox.warning(
                self,
                "未找到量化工具",
                f"未检测到量化程序：{exe}\n\n请前往「系统与代理设置」指定 llama-quantize.exe 路径。",
            )
            return

        # 转换前内存与磁盘空间校验
        q = self.quant_cb.currentText()
        est_bytes = int(src.stat().st_size * QUANT_RATIO[q][0])
        out_dir.mkdir(parents=True, exist_ok=True)
        free_disk = shutil.disk_usage(out_dir).free
        if est_bytes > free_disk:
            QMessageBox.critical(
                self,
                "磁盘空间不足",
                f"预估输出需 {est_bytes / (1024**3):.2f} GB，目标盘仅剩 {free_disk / (1024**3):.2f} GB，已阻断转换。",
            )
            return
        profile = self.get_profile()
        if profile and profile.free_ram_gb < 4.0:
            QMessageBox.warning(
                self,
                "空闲内存偏低告警",
                f"当前系统空闲内存仅 {profile.free_ram_gb:.2f} GB，量化大文件可能导致卡顿或失败。",
            )

        out_file = out_dir / f"{src.stem}-{q}.gguf"
        self.log_box.clear()
        self.progress.setRange(0, 0)  # 不确定进度动画
        self.start_btn.setEnabled(False)
        self._worker = _QuantizeWorker(str(exe), str(src), str(out_file), q)
        self._worker.log_sig.connect(self.log_box.appendPlainText)
        self._worker.done_sig.connect(self._on_done)
        self._worker.start()

    def _on_done(self, ok: bool, msg: str) -> None:
        self.progress.setRange(0, 100)
        self.progress.setValue(100 if ok else 0)
        self.start_btn.setEnabled(True)
        if ok:
            self.on_quantize_completed()
            QMessageBox.information(self, "量化完成", f"已生成 GGUF 模型并自动加入本地模型库：\n{msg}")
        else:
            QMessageBox.critical(self, "量化失败", f"转换未成功：{msg}")
