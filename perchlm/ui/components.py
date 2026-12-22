"""PerchLM 可复用组件。合并时原样复制；页面只传数据、接信号，不改组件内部数值。"""
from PySide6.QtCore import Qt, Signal, QSize
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtCore import QPointF
from PySide6.QtWidgets import (QComboBox, QDoubleSpinBox, QFrame, QHBoxLayout, QLabel,
                               QLineEdit, QMenu, QPlainTextEdit, QProgressBar, QPushButton,
                               QScrollArea, QSpinBox, QVBoxLayout, QWidget)

from .theme import T


def _icon(name: str, color: str = T.text2, size: int = 18) -> QIcon:
    """QPainter 线性图标，无外部依赖、无 emoji。"""
    pm = QPixmap(size * 2, size * 2)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    pen = QPen(QColor(color), 2.6)
    pen.setCapStyle(Qt.RoundCap); pen.setJoinStyle(Qt.RoundJoin)
    p.setPen(pen); p.setBrush(Qt.NoBrush)
    s = size * 2 / 24.0  # 24 网格
    def L(x1, y1, x2, y2): p.drawLine(QPointF(x1*s, y1*s), QPointF(x2*s, y2*s))
    def R(x, y, w, h, r=2): p.drawRoundedRect(x*s, y*s, w*s, h*s, r*s, r*s)
    def C(x, y, r): p.drawEllipse(QPointF(x*s, y*s), r*s, r*s)
    if name == "market":      # 店面
        L(4, 9, 5, 4); L(5, 4, 19, 4); L(19, 4, 20, 9); L(4, 9, 20, 9); R(6, 12, 12, 8)
    elif name == "library":   # 书架
        L(5, 4, 5, 20); L(10, 4, 10, 20); L(15, 5, 18, 19); L(4, 20, 20, 20)
    elif name == "chat":
        R(4, 5, 16, 11, 3); L(8, 16, 8, 20); L(8, 20, 13, 16)
    elif name == "quant":     # 压缩箭头
        L(12, 3, 12, 14); L(7, 9, 12, 14); L(17, 9, 12, 14); L(5, 20, 19, 20)
    elif name == "monitor":
        L(4, 19, 4, 10); L(10, 19, 10, 5); L(16, 19, 16, 13); L(4, 19, 20, 19)
    elif name == "ext":       # 拼图块（简化方块+凸起）
        R(5, 5, 14, 14, 3); C(12, 5, 2.4)
    elif name == "guide":
        C(12, 12, 8.5); L(15, 9, 13, 13); L(13, 13, 9, 15)
    elif name == "settings":
        C(12, 12, 3.2)
        for x1, y1, x2, y2 in [(12,3,12,6),(12,18,12,21),(3,12,6,12),(18,12,21,12),
                               (5.5,5.5,7.5,7.5),(16.5,16.5,18.5,18.5),(18.5,5.5,16.5,7.5),(7.5,16.5,5.5,18.5)]:
            L(x1, y1, x2, y2)
    elif name == "plus":
        L(12, 5, 12, 19); L(5, 12, 19, 12)
    elif name == "search":
        C(11, 11, 6); L(15.5, 15.5, 20, 20)
    elif name == "send":
        L(5, 12, 19, 12); L(13, 6, 19, 12); L(13, 18, 19, 12)
    elif name == "attach":
        L(12, 16, 12, 5); L(7, 10, 12, 5); L(17, 10, 12, 5); L(5, 20, 19, 20)
    elif name == "check":
        L(5, 13, 10, 18); L(10, 18, 19, 6)
    elif name == "file":
        L(7, 3, 14, 3); L(14, 3, 18, 7); L(18, 7, 18, 21); L(18, 21, 7, 21); L(7, 21, 7, 3)
    elif name == "folder":
        L(3, 7, 9, 7); L(9, 7, 11, 10); L(21, 10, 21, 19); L(21, 19, 3, 19); L(3, 19, 3, 7)
    elif name == "chevron":
        L(7, 10, 12, 15); L(12, 15, 17, 10)
    else:
        C(12, 12, 7)
    p.end()
    return QIcon(pm)


def label(text, obj="Body", wrap=False):
    w = QLabel(text); w.setObjectName(obj); w.setWordWrap(wrap); return w


def btn(text, obj=None, icon=None):
    b = QPushButton(text)
    if obj: b.setObjectName(obj)
    if icon: b.setIcon(_icon(icon, T.on_accent if obj == "Primary" else T.text2)); b.setIconSize(QSize(16, 16))
    b.setCursor(Qt.PointingHandCursor)
    return b


def vbox(parent=None, margins=(0, 0, 0, 0), spacing=10):
    lay = QVBoxLayout(parent); lay.setContentsMargins(*margins); lay.setSpacing(spacing); return lay


def hbox(parent=None, margins=(0, 0, 0, 0), spacing=10):
    lay = QHBoxLayout(parent); lay.setContentsMargins(*margins); lay.setSpacing(spacing); return lay


def card(margins=(16, 14, 16, 14), spacing=8):
    f = QFrame(); f.setObjectName("Card"); vbox(f, margins, spacing); return f


def scroll(widget):
    s = QScrollArea(); s.setWidgetResizable(True); s.setWidget(widget)
    s.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff); return s


class NavItem(QPushButton):
    def __init__(self, icon, text, parent=None):
        super().__init__(text, parent)
        self.setObjectName("NavItem"); self.setCursor(Qt.PointingHandCursor)
        self._icon_name = icon; self.setIconSize(QSize(18, 18)); self.set_active(False)

    def set_active(self, on):
        self.setProperty("active", "true" if on else "false")
        self.setIcon(_icon(self._icon_name, T.accent if on else T.text2))
        self.style().unpolish(self); self.style().polish(self)


class HardwarePill(QFrame):
    clicked = Signal()

    def __init__(self, text="硬件正常 · 7B 可流畅运行", parent=None):
        super().__init__(parent); self.setObjectName("Pill"); self.setFixedHeight(30)
        self.setCursor(Qt.PointingHandCursor)
        lay = hbox(self, (12, 0, 12, 0), 7)
        dot = QLabel("●"); dot.setStyleSheet(f"color:{T.accent};font-size:8px;")
        self.text_label = label(text, "Muted"); self.text_label.setStyleSheet(f"color:{T.text};")
        lay.addWidget(dot); lay.addWidget(self.text_label)

    def set_text(self, text): self.text_label.setText(text)
    def mousePressEvent(self, e): self.clicked.emit(); super().mousePressEvent(e)


class SegmentedControl(QFrame):
    changed = Signal(int)

    def __init__(self, options, parent=None):
        super().__init__(parent); self.setObjectName("Segmented"); self.setFixedHeight(34)
        lay = hbox(self, (3, 3, 3, 3), 2); self._btns = []
        for i, opt in enumerate(options):
            b = QPushButton(opt); b.setObjectName("SegItem"); b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, i=i: self.set_index(i)); lay.addWidget(b); self._btns.append(b)
        self._index = 0; self._refresh()

    def _refresh(self):
        for i, b in enumerate(self._btns):
            b.setProperty("active", "true" if i == self._index else "false")
            b.style().unpolish(b); b.style().polish(b)

    def set_index(self, i, emit=True):
        if i == self._index: return
        self._index = i; self._refresh()
        if emit: self.changed.emit(i)

    def index(self): return self._index


class ChipMenuButton(QPushButton):
    """芯片菜单：点击弹出选项。信号 selected(str)。"""
    selected = Signal(str)

    def __init__(self, text, options, parent=None):
        super().__init__(text + "  ▾", parent)
        self.setObjectName("Chip"); self.setCursor(Qt.PointingHandCursor)
        self._base = text; self._options = list(options); self._value = options[0] if options else ""
        self.clicked.connect(self._popup)

    def _popup(self):
        m = QMenu(self)
        for opt in self._options:
            act = m.addAction(("✓ " if opt == self._value else "   ") + opt)
            act.triggered.connect(lambda _=False, o=opt: self.set_value(o))
        m.exec(self.mapToGlobal(self.rect().bottomLeft()))

    def set_value(self, v, emit=True):
        self._value = v; self.setText(f"{self._base}：{v}  ▾")
        if emit: self.selected.emit(v)

    def value(self): return self._value


class Composer(QFrame):
    """统一输入卡片。信号：send_requested(text) / attach_requested / mode_changed(str) / model_changed(str)。"""
    send_requested = Signal(str)
    attach_requested = Signal()
    mode_changed = Signal(str)
    model_changed = Signal(str)

    def __init__(self, modes=("日常问答", "联网查资料", "生成文件"), models=("Qwen2.5-7B",), parent=None):
        super().__init__(parent); self.setObjectName("Raised")
        lay = vbox(self, (14, 10, 14, 10), 6)
        self.input = QPlainTextEdit()
        self.input.setPlaceholderText("输入你的问题，或描述要生成的文件…")
        self.input.setFixedHeight(52)
        self.input.setStyleSheet("background:transparent;border:none;padding:2px;")
        lay.addWidget(self.input)
        row = hbox(spacing=8)
        self.attach_btn = btn("", "Ghost", "attach"); self.attach_btn.setFixedWidth(36)
        self.attach_btn.setToolTip("添加文件或图片"); self.attach_btn.clicked.connect(self.attach_requested)
        self.mode_chip = ChipMenuButton("模式", list(modes)); self.mode_chip.set_value(modes[0], emit=False)
        self.mode_chip.selected.connect(self.mode_changed)
        self.model_chip = ChipMenuButton("模型", list(models)); self.model_chip.set_value(models[0], emit=False)
        self.model_chip.selected.connect(self.model_changed)
        self.send_btn = btn("发送", "Primary", "send"); self.send_btn.clicked.connect(self._send)
        row.addWidget(self.attach_btn); row.addWidget(self.mode_chip); row.addWidget(self.model_chip)
        row.addStretch(1); row.addWidget(label("回车发送 · Shift+回车换行", "Faint")); row.addWidget(self.send_btn)
        lay.addLayout(row)
        self.input.installEventFilter(self)

    def _send(self):
        text = self.input.toPlainText().strip()
        if text: self.send_requested.emit(text)

    def set_text(self, text):
        self.input.setPlainText(text); self.input.setFocus()

    def set_busy(self, busy):
        self.send_btn.setEnabled(not busy)
        self.send_btn.setText("生成中…" if busy else "发送")

    def eventFilter(self, obj, event):
        from PySide6.QtCore import QEvent
        if obj is self.input and event.type() == QEvent.KeyPress:
            if event.key() in (Qt.Key_Return, Qt.Key_Enter) and not (event.modifiers() & Qt.ShiftModifier):
                self._send(); return True
        return super().eventFilter(obj, event)


class ExampleCard(QFrame):
    clicked = Signal(str)

    def __init__(self, title, desc, prompt, parent=None):
        super().__init__(parent); self.setObjectName("Card"); self.setCursor(Qt.PointingHandCursor)
        self._prompt = prompt
        lay = vbox(self, (16, 14, 16, 14), 5)
        lay.addWidget(label(title, "CardTitle")); lay.addWidget(label(desc, "Muted", wrap=True))

    def mousePressEvent(self, e): self.clicked.emit(self._prompt); super().mousePressEvent(e)


class StepBar(QWidget):
    """人话步骤条。set_steps([(标题, 说明, 状态)]) 状态: done/doing/todo/fail。"""
    def __init__(self, parent=None):
        super().__init__(parent); self._lay = vbox(self, spacing=0)

    def set_steps(self, steps):
        while self._lay.count():
            item = self._lay.takeAt(0)
            if item.widget(): item.widget().deleteLater()
        marks = {"done": ("✓", T.accent), "doing": ("●", T.accent), "todo": ("○", T.text3), "fail": ("✕", T.danger)}
        for i, (title, desc, state) in enumerate(steps):
            row = hbox(spacing=10)
            mark, color = marks.get(state, marks["todo"])
            m = QLabel(mark); m.setFixedWidth(18); m.setAlignment(Qt.AlignCenter)
            m.setStyleSheet(f"color:{color};font-size:12px;")
            col = vbox(spacing=1)
            t = label(title, "Body"); t.setStyleSheet(f"color:{T.text if state != 'todo' else T.text3};")
            col.addWidget(t)
            if desc: col.addWidget(label(desc, "Faint"))
            row.addWidget(m, alignment=Qt.AlignTop); row.addLayout(col, 1)
            wrap = QWidget(); wrap.setLayout(row); self._lay.addWidget(wrap)
            if i < len(steps) - 1:
                line = QFrame(); line.setFixedWidth(1); line.setFixedHeight(12)
                line.setStyleSheet(f"background:{T.border};margin-left:8px;")
                self._lay.addWidget(line)


class FileResultCard(QFrame):
    open_file = Signal(); open_folder = Signal()

    def __init__(self, filename, meta, parent=None):
        super().__init__(parent); self.setObjectName("Card")
        lay = hbox(self, (16, 14, 16, 14), 12)
        icon = QLabel(); icon.setPixmap(_icon("file", T.accent, 22).pixmap(22, 22))
        col = vbox(spacing=2); col.addWidget(label(filename, "CardTitle")); col.addWidget(label(meta, "Muted"))
        b1 = btn("打开文件", "Primary"); b1.clicked.connect(self.open_file)
        b2 = btn("打开所在文件夹"); b2.clicked.connect(self.open_folder)
        lay.addWidget(icon); lay.addLayout(col, 1); lay.addWidget(b2); lay.addWidget(b1)


class FailureCard(QFrame):
    retry_simple = Signal(); retry_same = Signal(); show_details = Signal()

    def __init__(self, reason, parent=None):
        super().__init__(parent); self.setObjectName("Card")
        lay = vbox(self, (16, 14, 16, 14), 8)
        lay.addWidget(label("这次没能完成", "CardTitle"))
        lay.addWidget(label(reason, "Muted", wrap=True))
        row = hbox(spacing=8)
        b1 = btn("简化任务重试", "Primary"); b1.clicked.connect(self.retry_simple)
        b2 = btn("原样重试"); b2.clicked.connect(self.retry_same)
        b3 = btn("查看运行详情", "Ghost"); b3.clicked.connect(self.show_details)
        row.addWidget(b1); row.addWidget(b2); row.addWidget(b3); row.addStretch(1)
        lay.addLayout(row)


class ModelCard(QFrame):
    """模型卡片。action(str): download/use/delete/details。set_state 更新按钮与进度。"""
    action = Signal(str)

    def __init__(self, name, vendor, meta, fit_text, fit_ok=True, parent=None):
        super().__init__(parent); self.setObjectName("Card")
        lay = vbox(self, (16, 14, 16, 14), 7)
        top = hbox(spacing=8)
        col = vbox(spacing=1); col.addWidget(label(name, "CardTitle")); col.addWidget(label(vendor, "Faint"))
        self.fit = label(fit_text, "AccentText" if fit_ok else "WarnText")
        top.addLayout(col, 1); top.addWidget(self.fit, alignment=Qt.AlignTop)
        lay.addLayout(top)
        lay.addWidget(label(meta, "Muted", wrap=True))
        self.progress = QProgressBar(); self.progress.setRange(0, 100); self.progress.hide()
        lay.addWidget(self.progress)
        row = hbox(spacing=8)
        self.detail_btn = btn("详情", "Ghost"); self.detail_btn.clicked.connect(lambda: self.action.emit("details"))
        self.main_btn = btn("下载")
        self.main_btn.setStyleSheet(f"color:{T.accent};border-color:#2E4A3E;"); self.main_btn.clicked.connect(lambda: self.action.emit(self._main_action))
        self._main_action = "download"
        row.addWidget(self.detail_btn); row.addStretch(1); row.addWidget(self.main_btn)
        lay.addLayout(row)

    def set_state(self, state, percent=0):
        """state: available/downloading/downloaded/current/failed"""
        mapping = {"available": ("下载", "download", True), "downloading": ("下载中…", "cancel", False),
                   "downloaded": ("设为当前模型", "use", True), "current": ("当前模型", "use", False),
                   "failed": ("重试下载", "download", True)}
        text, act, enabled = mapping.get(state, mapping["available"])
        self.main_btn.setText(text); self._main_action = act; self.main_btn.setEnabled(enabled)
        self.progress.setVisible(state == "downloading"); self.progress.setValue(percent)


class PluginRow(QFrame):
    toggled = Signal(bool); configure = Signal()

    def __init__(self, name, desc, enabled=False, parent=None):
        super().__init__(parent); self.setObjectName("Card")
        lay = hbox(self, (16, 12, 16, 12), 12)
        icon = QLabel(); icon.setPixmap(_icon("ext", T.text2, 20).pixmap(20, 20))
        col = vbox(spacing=2); col.addWidget(label(name, "CardTitle")); col.addWidget(label(desc, "Muted", wrap=True))
        from PySide6.QtWidgets import QCheckBox
        self.switch = QCheckBox("启用"); self.switch.setChecked(enabled)
        self.switch.toggled.connect(self.toggled)
        cfg = btn("设置", "Ghost"); cfg.clicked.connect(self.configure)
        lay.addWidget(icon); lay.addLayout(col, 1); lay.addWidget(cfg); lay.addWidget(self.switch)


class GuideSteps(QWidget):
    """入门四步进度。set_current(0-3)。"""
    def __init__(self, steps, parent=None):
        super().__init__(parent); self._steps = steps; self._lay = hbox(self, spacing=0)
        self._items = []
        for i, (title, desc) in enumerate(steps):
            col = vbox(spacing=4)
            num = QLabel(str(i + 1)); num.setFixedSize(28, 28); num.setAlignment(Qt.AlignCenter)
            col.addWidget(num); col.addWidget(label(title, "SectionTitle")); col.addWidget(label(desc, "Muted", wrap=True))
            w = QWidget(); w.setLayout(col); self._lay.addWidget(w, 1); self._items.append(num)
            if i < len(steps) - 1:
                line = QFrame(); line.setObjectName("Divider"); self._lay.addWidget(line, 1)
        self.set_current(0)

    def set_current(self, idx):
        for i, num in enumerate(self._items):
            if i < idx:
                num.setText("✓"); num.setStyleSheet(f"background:{T.accent};color:{T.on_accent};border-radius:14px;font-weight:600;")
            elif i == idx:
                num.setText(str(i + 1)); num.setStyleSheet(f"background:{T.accent_soft};color:{T.accent};border:1px solid {T.accent};border-radius:14px;font-weight:600;")
            else:
                num.setText(str(i + 1)); num.setStyleSheet(f"background:{T.raised};color:{T.text3};border-radius:14px;")


class SwitchRow(QWidget):
    toggled = Signal(bool)

    def __init__(self, title, desc="", checked=False, parent=None):
        super().__init__(parent)
        lay = hbox(self, spacing=12)
        col = vbox(spacing=1); col.addWidget(label(title, "Body"))
        if desc: col.addWidget(label(desc, "Faint", wrap=True))
        from PySide6.QtWidgets import QCheckBox
        self.switch = QCheckBox(); self.switch.setChecked(checked); self.switch.toggled.connect(self.toggled)
        lay.addLayout(col, 1); lay.addWidget(self.switch)


class InspectorDrawer(QFrame):
    """高级模式检查器抽屉（312px）：采样参数/接口/双模型/文件输出/项目模式全部收纳于此。"""
    param_changed = Signal(str, object)

    def __init__(self, parent=None):
        super().__init__(parent); self.setObjectName("Panel"); self.setFixedWidth(T.drawer_w)
        outer = vbox(self, (16, 14, 16, 14), 12)
        outer.addWidget(label("高级设置", "CardTitle"))
        body = QWidget(); lay = vbox(body, spacing=14)

        def section(title):
            lay.addWidget(label(title, "SectionTitle"))

        def spin_row(name, key, lo, hi, val, step, decimals=2):
            row = hbox(spacing=8); row.addWidget(label(name, "Muted"), 1)
            s = QDoubleSpinBox() if decimals else QSpinBox()
            s.setRange(lo, hi); s.setValue(val); s.setSingleStep(step); s.setFixedWidth(92)
            if decimals: s.setDecimals(decimals)
            s.valueChanged.connect(lambda v, k=key: self.param_changed.emit(k, v))
            row.addWidget(s); lay.addLayout(row); return s

        section("生成参数")
        self.temperature = spin_row("温度", "temperature", 0, 2, 0.7, 0.05)
        self.top_p = spin_row("Top-P", "top_p", 0, 1, 0.9, 0.05)
        self.top_k = spin_row("Top-K", "top_k", 1, 200, 40, 1, decimals=0)
        self.max_tokens = spin_row("最大长度", "max_tokens", 128, 32768, 2048, 128, decimals=0)
        self.repeat = spin_row("重复惩罚", "repeat_penalty", 1, 2, 1.1, 0.05)
        section("系统提示词")
        self.system_prompt = QPlainTextEdit("你是一个乐于助人的中文 AI 助手。")
        self.system_prompt.setFixedHeight(64)
        self.system_prompt.textChanged.connect(
            lambda: self.param_changed.emit("system_prompt", self.system_prompt.toPlainText()))
        lay.addWidget(self.system_prompt)
        section("本地接口")
        self.endpoint = QLineEdit("http://127.0.0.1:11435/v1"); self.endpoint.setReadOnly(True)
        lay.addWidget(self.endpoint)
        section("双模型协作")
        self.dual_switch = SwitchRow("启用子模型", "主模型规划，子模型执行子任务")
        self.dual_switch.toggled.connect(lambda v: self.param_changed.emit("dual_model", v))
        lay.addWidget(self.dual_switch)
        self.sub_model = QComboBox(); self.sub_model.addItems(["Qwen2.5-1.5B（本地）"])
        self.sub_model.currentTextChanged.connect(lambda v: self.param_changed.emit("sub_model", v))
        lay.addWidget(self.sub_model)
        section("文件输出")
        self.file_output = QComboBox(); self.file_output.addItems(["只显示文字", "自动生成 Word/PPT/报告"])
        self.file_output.currentTextChanged.connect(lambda v: self.param_changed.emit("file_output", v))
        lay.addWidget(self.file_output)
        self.exec_mode = QComboBox(); self.exec_mode.addItems(["自动（推荐）", "自由执行", "引导执行"])
        self.exec_mode.currentTextChanged.connect(lambda v: self.param_changed.emit("exec_mode", v))
        lay.addWidget(self.exec_mode)
        section("本地项目模式")
        self.project_switch = SwitchRow("启用项目模式", "可读写工作区、运行脚本")
        self.project_switch.toggled.connect(lambda v: self.param_changed.emit("project_mode", v))
        lay.addWidget(self.project_switch)
        self.workspace = QLineEdit("~/.perchlm/projects/local_workspace")
        self.workspace.textChanged.connect(lambda v: self.param_changed.emit("workspace", v))
        lay.addWidget(self.workspace)
        lay.addStretch(1)
        outer.addWidget(scroll(body), 1)
