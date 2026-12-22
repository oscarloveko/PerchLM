"""页面 1：首页 · 模型市场与多任务下载队列。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Callable, Dict, Optional
from urllib.parse import unquote

from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QProgressBar,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from perchlm.core.config import AppConfig
from perchlm.core.downloader import (
    DownloadProgress,
    DownloadStatus,
    DownloadTask,
    ModelDownloadManager,
    ModelSource,
    ProxyConfig,
)
from perchlm.core.hardware import HardwareProfile, recommended_param_range
from perchlm.core.market import MarketCatalogManager, MarketModelItem, search_gguf_models
from perchlm.ui import kit_ui as components
from perchlm.ui.components import HardwarePill
from perchlm.ui.layout_utils import fit_dialog

#: 筛选条统一高度：两个胶囊对齐 Kit 输入框的自然高度（QLineEdit 的 padding + min-height
#: 由 Kit QSS 决定，写死更小的值会被样式表顶回去），这样横排连成一条。
BAR_H = 38

#: 胶囊尾部的下拉箭头：用「▼」（字体必带）而不是细三角，避免缺字变豆腐块。
CARET = " ▼"

#: 排序选项：QComboBox 与「排序 ▼」胶囊共用同一份清单。
SORT_OPTIONS = ("默认排序", "参数量从大到小", "文件从大到小", "名称 A→Z")

#: 快速筛选的展示名（菜单勾选项 + 胶囊标题复用）。
QUICK_FILTER_LABELS = {"all": "全部模型", "fit": "我的电脑能流畅运行", "downloaded": "已下载"}


def _mark(active: bool) -> str:
    """菜单项前缀：当前生效项打点（不用 ✓，缺字环境会渲染成豆腐块）。"""
    return "• " if active else "    "


class _DownloadWorker(QThread):
    progress_sig = Signal(object)
    finished_sig = Signal(str, str)
    failed_sig = Signal(str, str)
    paused_sig = Signal(str)
    cancelled_sig = Signal(str)

    def __init__(self, mgr: ModelDownloadManager, task: DownloadTask) -> None:
        super().__init__()
        self.mgr = mgr
        self.task = task

    def run(self) -> None:
        try:
            out = asyncio.run(
                self.mgr.download_task(
                    self.task,
                    on_progress=lambda p: self.progress_sig.emit(p),
                )
            )
        except asyncio.CancelledError:
            self.cancelled_sig.emit(self.task.task_id)
            return
        except Exception as exc:
            self.failed_sig.emit(self.task.task_id, str(exc))
            return
        if self.task.status == DownloadStatus.PAUSED:
            self.paused_sig.emit(self.task.task_id)
        elif self.task.status == DownloadStatus.CANCELLED:
            self.cancelled_sig.emit(self.task.task_id)
        else:
            self.finished_sig.emit(self.task.task_id, str(out))


class _OnlineSearchWorker(QThread):
    """后台联网搜索 GGUF 模型，避免阻塞界面。"""

    done_sig = Signal(object, list)

    def __init__(self, query: str, limit_repos: int, proxy_url: Optional[str]) -> None:
        super().__init__()
        self.query = query
        self.limit_repos = limit_repos
        self.proxy_url = proxy_url

    def run(self) -> None:
        try:
            items, errors = search_gguf_models(
                self.query,
                limit_repos=self.limit_repos,
                proxy=self.proxy_url,
            )
            self.done_sig.emit(items, errors)
        except Exception as exc:  # noqa: BLE001
            self.done_sig.emit([], [str(exc)])


class _AddCustomModelDialog(QDialog):
    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("添加自定义模型源")
        fit_dialog(self, 480, 320)
        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.name_in = QLineEdit()
        self.name_in.setPlaceholderText("例如：My-Qwen2.5-7B-Q4")
        self.author_in = QLineEdit("Custom")
        self.url_in = QLineEdit()
        self.url_in.setPlaceholderText("直接填写 .gguf 或模型直链 URL")
        self.param_in = QComboBox()
        self.param_in.addItems(["1B", "3B", "7B", "13B", "34B", "70B"])
        self.param_in.setCurrentText("7B")
        self.quant_in = QLineEdit("Q4_K_M")
        self.size_in = QLineEdit("4.5")
        self.task_in = QComboBox()
        self.task_in.addItems(["文本对话", "代码", "多模态视觉"])

        form.addRow("模型名称：", self.name_in)
        form.addRow("作者/机构：", self.author_in)
        form.addRow("下载直链 URL：", self.url_in)
        form.addRow("参数量：", self.param_in)
        form.addRow("量化等级：", self.quant_in)
        form.addRow("预估大小 (GB)：", self.size_in)
        form.addRow("任务类型：", self.task_in)
        layout.addLayout(form)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        layout.addWidget(btns)

    def build_item(self) -> Optional[MarketModelItem]:
        name = self.name_in.text().strip()
        url = self.url_in.text().strip()
        if not name or not url:
            return None
        try:
            size_gb = float(self.size_in.text().strip() or "4.0")
        except ValueError:
            size_gb = 4.0
        path_part = url.split("?", 1)[0].split("#", 1)[0].rstrip("/")
        fname = unquote(path_part.split("/")[-1]) or f"{name}.gguf"
        return MarketModelItem(
            model_id=f"custom_{abs(hash(url)) % 10**6}",
            name=name,
            author=self.author_in.text().strip() or "Custom",
            base_model=name,
            series="自定义",
            param_size=self.param_in.currentText(),
            param_b_num=7.0,
            quant_type=self.quant_in.text().strip() or "Q4_K_M",
            model_format="GGUF",
            task_type=self.task_in.currentText(),
            size_gb=size_gb,
            license_name="Custom",
            source=ModelSource.CUSTOM.value,
            download_url=url,
            filename=fname,
            summary="用户手动添加的自定义模型源。",
            example_prompt="你好，请做个自我介绍。",
            recommended_use="自定义本地推理",
        )


class MarketPage(QWidget):
    """首页模型市场 + 筛选器 + 实时分片下载队列。"""

    def __init__(
        self,
        config: AppConfig,
        get_profile: Callable[[], Optional[HardwareProfile]],
        on_download_completed: Callable[[], None],
        on_set_current_model: Optional[Callable[[str], object]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.config = config
        self.get_profile = get_profile
        self.on_download_completed = on_download_completed
        self.on_set_current_model = on_set_current_model
        self.catalog = MarketCatalogManager()
        self.download_mgr = self._create_download_manager()
        self._workers: Dict[str, _DownloadWorker] = {}
        self._resume_pending: set[str] = set()
        self._queue_widgets: Dict[str, Dict[str, QWidget]] = {}
        self._online_worker: Optional[_OnlineSearchWorker] = None
        self._page_size = 40
        self._shown = self._page_size
        self._init_ui()
        self.refresh_cards()
        # 首次启动还没有在线目录时，自动联网拉取热门 GGUF 模型
        if not any(it.repo_id for it in self.catalog.items):
            QTimer.singleShot(800, lambda: self._on_online_search(auto=True))

    def _create_download_manager(self) -> ModelDownloadManager:
        proxy = ProxyConfig(
            global_enabled=self.config.global_proxy_enabled,
            global_proxy=self.config.global_proxy_url,
            per_source_proxy={
                ModelSource.HUGGINGFACE: self.config.hf_proxy_url or None,
                ModelSource.MODELSCOPE: "" if self.config.modelscope_direct else None,
            },
        )
        return ModelDownloadManager(
            root_dir=Path(self.config.download_dir),
            proxy_config=proxy,
            max_concurrent_tasks=self.config.max_concurrent_downloads,
            chunks_per_task=self.config.chunks_per_download,
            chunk_size_bytes=self.config.chunk_size_mb * 1024 * 1024,
        )

    def reload_config(self, config: AppConfig) -> None:
        self.config = config
        self.download_mgr = self._create_download_manager()

    def _init_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(*components.page_margins())
        layout.setSpacing(14)

        # ---- 页眉：Kit PageHeader，右上角是硬件 Pill ----
        header = components.PageHeader(
            "首页 · 模型市场",
            "按你的硬件推荐 · 国内镜像下载 · 断点续传",
        )
        # 次级操作收成 32px Kit 图标按钮，把页眉右侧的视觉重心留给硬件 Pill。
        self.online_btn = components.button("", kind="ghost", icon_name="search")
        self.online_btn.setFixedSize(32, 32)
        self.online_btn.setToolTip("联网搜索 GGUF 模型（搜索框内回车同效）")
        self.online_btn.clicked.connect(lambda: self._on_online_search())
        refresh_btn = components.button("", kind="ghost", icon_name="refresh")
        refresh_btn.setFixedSize(32, 32)
        refresh_btn.setToolTip("刷新本地缓存并重新计算硬件适配")
        refresh_btn.clicked.connect(self._on_refresh_cache)
        add_btn = components.button("", kind="ghost", icon_name="plus")
        add_btn.setFixedSize(32, 32)
        add_btn.setToolTip("添加自定义模型源")
        add_btn.clicked.connect(self._on_add_custom)
        for widget in (add_btn, refresh_btn, self.online_btn):
            header.add_action(widget)
        self._hw_profile_ref = None
        self.hw_pill = HardwarePill()
        self.hw_pill.set_text("正在检测硬件…")
        header.add_action(self.hw_pill)
        layout.addWidget(header)

        # ---- 筛选条：一条横排 —— 占满宽度的 Kit 输入框 +「筛选 ▼」「排序 ▼」两个 Kit 胶囊 ----
        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.search_in = QLineEdit()
        self.search_in.setPlaceholderText("搜索模型名称、作者或用途…")
        self.search_in.setClearButtonEnabled(True)
        self.search_in.setMinimumWidth(220)
        # 高度不写死：Kit QSS 的 padding + min-height 就是筛选条统一高度。
        self.search_in.setFixedHeight(BAR_H)
        self.search_in.textChanged.connect(self.refresh_cards)
        self.search_in.returnPressed.connect(self._on_online_search)
        bar.addWidget(self.search_in, 1)

        # 快速筛选状态（all / fit / downloaded），由「筛选 ▼」菜单驱动。
        self._quick_filter = "all"
        self.filter_btn = components.chip("筛选" + CARET, checkable=True)
        self.filter_btn.setFixedHeight(BAR_H)
        self.filter_btn.setToolTip("快速筛选（能流畅运行 / 已下载）与精确筛选（来源 / 格式 / 参数 / 任务）")
        self.filter_btn.clicked.connect(self._open_filter_menu)
        bar.addWidget(self.filter_btn)

        # 排序：可见控件是 Kit 胶囊菜单（同参考图），sort_cb 保留为状态载体与既有接口。
        self.sort_cb = QComboBox()
        self.sort_cb.addItems(list(SORT_OPTIONS))
        self.sort_cb.currentTextChanged.connect(self.refresh_cards)
        self.sort_cb.currentTextChanged.connect(self._sync_sort_chip)
        self.sort_cb.setVisible(False)
        self.sort_chip = components.chip("排序" + CARET, checkable=True)
        self.sort_chip.setFixedHeight(BAR_H)
        self.sort_chip.setToolTip("切换模型列表排序方式")
        self.sort_chip.clicked.connect(self._open_sort_menu)
        bar.addWidget(self.sort_chip)
        layout.addLayout(bar)

        # ---- 精确筛选（来源 / 格式 / 参数 / 任务）：状态与行为保留，入口收进「筛选 ▼」菜单，
        #      这样筛选条只有一条，和 Kit 参考图一致；四个下拉本身不占布局位。
        self.source_cb = QComboBox()
        self.source_cb.addItems(["全部", "modelscope", "huggingface", "custom"])
        self.fmt_cb = QComboBox()
        self.fmt_cb.addItems(["全部", "GGUF", "GPTQ", "AWQ"])
        self.param_cb = QComboBox()
        self.param_cb.addItems(["全部", "1B", "3B", "7B", "13B", "34B", "70B"])
        self.task_cb = QComboBox()
        self.task_cb.addItems(["全部", "文本对话", "代码", "多模态视觉"])
        for combo in (self.source_cb, self.fmt_cb, self.param_cb, self.task_cb):
            combo.setParent(self)
            combo.currentTextChanged.connect(self.refresh_cards)
            combo.setVisible(False)

        # 联网搜索状态行：只在真正有内容时出现，空闲时不占高度。
        self.online_status_lbl = components.label(
            "", kind="Hint", wrap=True
        )
        self.online_status_lbl.setVisible(False)
        layout.addWidget(self.online_status_lbl)

        # ---- 模型卡片网格 ----
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.cards_container = QWidget()
        self.cards_container.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.cards_grid = QGridLayout(self.cards_container)
        # 卡片间距对齐参考图（16px），比原来的 12px 更透气。
        self.cards_grid.setHorizontalSpacing(16)
        self.cards_grid.setVerticalSpacing(16)
        self.cards_grid.setContentsMargins(0, 0, 6, 0)
        self.cards_grid.setColumnStretch(0, 1)
        self.cards_grid.setColumnStretch(1, 1)
        scroll.setWidget(self.cards_container)
        layout.addWidget(scroll, 1)

        # ---- 下载队列（保留全部任务信息） ----
        queue = components.Card("下载队列", "支持多分片并发、断点续传与 SHA256 校验；取消会清理残片。", object_name="SoftCard")
        self.queue_count_lbl = components.label("当前无活跃下载任务", kind="Hint")
        queue.add(self.queue_count_lbl)
        self.queue_list_layout = QVBoxLayout()
        self.queue_list_layout.setSpacing(6)
        queue.add_layout(self.queue_list_layout)
        layout.addWidget(queue)

    # ------------------------------------------------ 快速筛选 / 精确筛选 / 排序
    def _set_quick_filter(self, key: str) -> None:
        """快速筛选：all / fit / downloaded（菜单勾选与胶囊标题一起跟随）。"""
        self._quick_filter = key
        self._sync_filter_pill()
        self.refresh_cards()

    def _exact_combos(self) -> tuple:
        return (
            ("来源", self.source_cb),
            ("格式", self.fmt_cb),
            ("参数", self.param_cb),
            ("任务", self.task_cb),
        )

    def _has_exact_filters(self) -> bool:
        """四类精确筛选里是否有任何一项不是「全部」。"""
        return any(cb.currentText() not in ("", "全部") for _name, cb in self._exact_combos())

    def _sync_filter_pill(self) -> None:
        """「筛选 ▼」胶囊：标题显示当前筛选，命中条件时用 Kit 选中态描边。"""
        quick = getattr(self, "_quick_filter", "all")
        exact = self._has_exact_filters()
        quick_label = QUICK_FILTER_LABELS.get(quick, "") if quick != "all" else ""
        if quick_label:
            self.filter_btn.setText(f"筛选：{quick_label}{CARET}")
        elif exact:
            self.filter_btn.setText("筛选：已启用" + CARET)
        else:
            self.filter_btn.setText("筛选" + CARET)
        self.filter_btn.setChecked(bool(quick_label) or exact)

    def _set_exact_filter(self, combo: QComboBox, text: str) -> None:
        """从菜单里选精确筛选：写回同名 QComboBox，走原有 currentTextChanged 刷新。"""
        if combo.currentText() != text:
            combo.setCurrentText(text)
        self._sync_filter_pill()

    def _build_filter_menu(self) -> QMenu:
        """「筛选 ▼」的菜单：快速筛选 + 四类精确筛选，打点项就是当前生效条件。"""
        menu = QMenu(self)
        quick = getattr(self, "_quick_filter", "all")
        for key in ("all", "fit", "downloaded"):
            name = QUICK_FILTER_LABELS[key]
            act = menu.addAction(_mark(quick == key) + name)
            act.triggered.connect(lambda _=False, k=key: self._set_quick_filter(k))
        menu.addSeparator()
        for title, combo in self._exact_combos():
            sub = menu.addMenu(f"{title}：{combo.currentText()}")
            for index in range(combo.count()):
                option = combo.itemText(index)
                act = sub.addAction(_mark(option == combo.currentText()) + option)
                act.triggered.connect(lambda _=False, c=combo, o=option: self._set_exact_filter(c, o))
        menu.addSeparator()
        menu.addAction("清除全部筛选").triggered.connect(self._clear_filters)
        return menu

    def _open_filter_menu(self) -> None:
        """点「筛选 ▼」：弹出上面那份菜单并刷新胶囊状态。"""
        menu = self._build_filter_menu()
        menu.exec(self.filter_btn.mapToGlobal(self.filter_btn.rect().bottomLeft()))
        self._sync_filter_pill()

    def _build_sort_menu(self) -> QMenu:
        """「排序 ▼」的菜单：与 sort_cb 同一份排序清单。"""
        menu = QMenu(self)
        current = self.sort_cb.currentText()
        for option in SORT_OPTIONS:
            act = menu.addAction(_mark(option == current) + option)
            act.triggered.connect(lambda _=False, o=option: self._set_sort(o))
        return menu

    def _open_sort_menu(self) -> None:
        """点「排序 ▼」：弹出排序清单，选中项写回 sort_cb 走原有刷新。"""
        menu = self._build_sort_menu()
        menu.exec(self.sort_chip.mapToGlobal(self.sort_chip.rect().bottomLeft()))
        self._sync_sort_chip(self.sort_cb.currentText())

    def _set_sort(self, text: str) -> None:
        if self.sort_cb.currentText() != text:
            self.sort_cb.setCurrentText(text)  # 触发 currentTextChanged -> 重新排序
        self._sync_sort_chip(self.sort_cb.currentText())

    def _sync_sort_chip(self, text: str) -> None:
        """sort_cb 变更（含代码里 setCurrentText）时，把「排序 ▼」胶囊标题同步过去。"""
        chip = getattr(self, "sort_chip", None)
        if chip is None:
            return
        chip.setText(("排序：" + text if text and text != SORT_OPTIONS[0] else "排序") + CARET)
        chip.setChecked(bool(text) and text != SORT_OPTIONS[0])

    def _sync_hw_pill(self) -> None:
        """页眉硬件 Pill：与模型卡片共用同一推荐判定，只在硬件重新检测后才重算。"""
        try:
            profile = self.get_profile()
        except Exception:
            profile = None
        if profile is None:
            self._hw_profile_ref = None
            self.hw_pill.set_text("正在检测硬件…")
            return
        if profile is getattr(self, "_hw_profile_ref", None):
            return
        self._hw_profile_ref = profile
        try:
            param_range = recommended_param_range(profile)
        except Exception:
            param_range = ""
        gpu = profile.get_primary_gpu()
        prefix = "硬件正常 · " if (gpu and gpu.is_dedicated) else "共享内存 · "
        if not param_range or param_range.startswith("暂不推荐"):
            text = "硬件受限 · 暂不推荐本地大模型"
        elif "可运行" in param_range:
            text = f"{prefix}{param_range}"
        else:
            text = f"{prefix}{param_range} 可流畅运行"
        self.hw_pill.set_text(text)

    def _downloaded_path(self, m: MarketModelItem) -> Path:
        def safe(value: str, fallback: str) -> str:
            text = str(value or "").strip() or fallback
            for ch in '<>:"/\\|?*':
                text = text.replace(ch, "_")
            return text

        filename = str(m.filename).replace("\\", "/").rsplit("/", 1)[-1].split("?", 1)[0]
        return (
            Path(self.config.download_dir)
            / safe(m.author, "unknown")
            / safe(m.name, "model")
            / safe(m.quant_type, "quant")
            / safe(filename, "model.gguf")
        )

    def _is_downloaded(self, m: MarketModelItem) -> bool:
        try:
            path = self._downloaded_path(m)
            return path.is_file() and path.stat().st_size > 0
        except Exception:
            return False

    def _sorted_items(self, items: list) -> list:
        mode = self.sort_cb.currentText() if hasattr(self, "sort_cb") else "默认排序"
        if mode == "参数量从大到小":
            return sorted(items, key=lambda x: float(x.param_b_num or 0.0), reverse=True)
        if mode == "文件从大到小":
            return sorted(items, key=lambda x: float(x.size_gb or 0.0), reverse=True)
        if mode == "名称 A→Z":
            return sorted(items, key=lambda x: x.name.lower())
        return list(items)

    def refresh_cards(self) -> None:
        self._sync_hw_pill()
        self._shown = self._page_size
        self._render_cards()

    def _render_cards(self) -> None:
        while self.cards_grid.count():
            item = self.cards_grid.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        items = self.catalog.filter_items(
            keyword=self.search_in.text(),
            source=self.source_cb.currentText(),
            model_format=self.fmt_cb.currentText(),
            param_size=self.param_cb.currentText(),
            task_type=self.task_cb.currentText(),
        )
        profile = self.get_profile()
        if getattr(self, "_quick_filter", "all") == "fit" and profile is not None:
            items = [m for m in items if m.hardware_fit_status(profile)[0].startswith("推荐")]
        elif getattr(self, "_quick_filter", "all") == "downloaded":
            items = [m for m in items if self._is_downloaded(m)]
        items = self._sorted_items(items)
        if not items:
            clear_btn = components.button("清除筛选", kind="ghost")
            clear_btn.clicked.connect(self._clear_filters)
            empty = components.EmptyState(
                "没有匹配的模型",
                "换个关键词，或清除筛选后重试；也可以联网搜索在线 GGUF 模型。",
                icon_name="store",
                action=clear_btn,
            )
            self.cards_grid.addWidget(empty, 0, 0, 1, 2)
            return

        visible = items[: self._shown]
        for idx, m in enumerate(visible):
            card = self._build_model_card(m, profile)
            self.cards_grid.addWidget(card, idx // 2, idx % 2)
        if len(items) > len(visible):
            more_btn = components.button(f"加载更多（还剩 {len(items) - len(visible)} 个）", kind="ghost")
            more_btn.clicked.connect(self._load_more)
            self.cards_grid.addWidget(more_btn, (len(visible) + 1) // 2, 0, 1, 2)

    def _clear_filters(self) -> None:
        self.search_in.clear()
        for _name, combo in self._exact_combos():
            combo.setCurrentIndex(0)
        self._set_quick_filter("all")

    def _load_more(self) -> None:
        self._shown += self._page_size
        self._render_cards()

    def _on_online_search(self, auto: bool = False) -> None:
        if self._online_worker is not None and self._online_worker.isRunning():
            return
        query = self.search_in.text().strip()
        proxy_cfg = ProxyConfig(
            global_enabled=self.config.global_proxy_enabled,
            global_proxy=self.config.global_proxy_url,
            per_source_proxy={
                ModelSource.HUGGINGFACE: self.config.hf_proxy_url or None,
                ModelSource.MODELSCOPE: "" if self.config.modelscope_direct else None,
            },
        )
        proxy_url = proxy_cfg.resolve_proxy(ModelSource.HUGGINGFACE)
        self.online_btn.setEnabled(False)
        self._set_online_status(
            f"正在联网搜索「{query}」的 GGUF 模型..." if query else "正在联网拉取热门 GGUF 模型..."
        )
        self._online_worker = _OnlineSearchWorker(query, 24, proxy_url)
        self._online_worker.done_sig.connect(
            lambda items, errors, is_auto=auto: self._on_online_done(items, errors, is_auto)
        )
        self._online_worker.start()

    def _set_online_status(self, text: str) -> None:
        """联网搜索状态行：有内容才显示，空闲时不占筛选条下面的高度。"""
        self.online_status_lbl.setText(text)
        self.online_status_lbl.setVisible(bool(text))

    def _on_online_done(self, items: list, errors: list, auto: bool = False) -> None:
        self.online_btn.setEnabled(True)
        if items:
            added, updated = self.catalog.merge_items(items)
            self.refresh_cards()
            self._set_online_status(
                f"联网搜索完成：获取 {len(items)} 个可部署 GGUF 模型"
                f"（新增 {added}，更新 {updated}，当前市场共 {len(self.catalog.items)} 个）。"
            )
            return
        detail = "；".join(str(e) for e in errors[:2]) if errors else "未找到包含单文件 GGUF 的模型"
        self._set_online_status(f"联网搜索未获取到模型：{detail}")
        if not auto:
            QMessageBox.warning(
                self,
                "联网搜索未获取到模型",
                f"{detail}\n\n请检查网络连接；若 Hugging Face 访问受限，"
                "可在「系统与代理设置」中为 Hugging Face 单独配置代理后重试。",
            )

    def _build_model_card(self, m: MarketModelItem, profile: Optional[HardwareProfile]) -> QFrame:
        """Kit ModelCard：数据全来自真实条目与真实下载状态。"""
        from perchlm.ui.components import ModelCard

        fit_text, _fit_color = m.hardware_fit_status(profile)
        fit_ok = fit_text.startswith("推荐")
        meta = " · ".join(x for x in (f"{m.param_size}", f"{m.size_gb:.2f} GB", m.quant_type, m.task_type) if x)
        card = ModelCard(m.name, m.author, meta, fit_text, fit_ok=fit_ok)
        # 描述：卡面恢复「这是什么模型/适合干什么」，两行截断，全文在 tooltip 与详情里
        desc_text = str(getattr(m, "summary", "") or "").strip() or (
            f"{m.task_type or '通用'}任务，本地 GGUF 模型；量化 {m.quant_type or '未知'}，"
            f"大小约 {m.size_gb:.2f} GB。"
        )
        desc = QLabel(desc_text)
        desc.setObjectName("Muted")
        desc.setWordWrap(True)
        desc.setMaximumHeight(QFontMetrics(desc.font()).lineSpacing() * 2 + 6)
        desc.setToolTip(desc_text)
        desc.setCursor(Qt.CursorShape.PointingHandCursor)
        desc.mousePressEvent = lambda _e, item=m: self._show_detail(item)  # type: ignore[assignment]
        # 插到「详情/下载」按钮行之前（Kit ModelCard 布局：标题行、meta、进度条、按钮行）
        layout = card.layout()
        if layout is not None:
            layout.insertWidget(max(0, layout.count() - 1), desc)
        card.detail_btn.clicked.disconnect()
        card.detail_btn.clicked.connect(lambda _=False, item=m: self._show_detail(item))

        active = self._active_task_for(m)
        if active is not None:
            total = int(getattr(active, "total_bytes", 0) or 0)
            percent = int(100 * active.downloaded_bytes / total) if total else 0
            card.set_state("downloading", percent)
        elif self._is_downloaded(m):
            card.set_state("downloaded")
        else:
            card.set_state("available")

        def _on_action(action: str, item=m) -> None:
            if action == "download":
                self._start_download(item)
            elif action == "use":
                self._set_current(item)
            elif action == "details":
                self._show_detail(item)
            elif action == "cancel":
                self._cancel_task_for(item)

        card.action.connect(_on_action)
        card.setToolTip(m.summary)
        return card

    def _cancel_task_for(self, m: MarketModelItem) -> None:
        task = self._active_task_for(m)
        if task is None:
            return
        try:
            task.cancel_requested = True
        except Exception:
            pass
        try:
            self.download_mgr.cancel(task.task_id)
        except Exception:
            pass

    def _active_task_for(self, m: MarketModelItem):
        try:
            for task in self.download_mgr.tasks.values():
                if str(task.filename).split("/")[-1] == str(m.filename).split("/")[-1] and task.status in (
                    DownloadStatus.QUEUED, DownloadStatus.DOWNLOADING,
                ):
                    return task
        except Exception:
            return None
        return None

    def _show_detail(self, m: MarketModelItem) -> None:
        QMessageBox.information(
            self,
            f"模型详情 — {m.name}",
            (
                f"基础底座：{m.base_model}\n"
                f"参数量：{m.param_size}  |  量化方式：{m.quant_type}  |  文件大小：{m.size_gb:.2f} GB\n"
                f"开源协议：{m.license_name}  |  数据源：{m.source}\n\n"
                f"简介：{m.summary}\n\n"
                f"推荐用途：{m.recommended_use}\n\n"
                f"示例提示词：\n「{m.example_prompt}」\n\n"
                f"下载地址：\n{m.download_url}"
            ),
        )

    def _on_add_custom(self) -> None:
        dlg = _AddCustomModelDialog(self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            item = dlg.build_item()
            if item:
                self.catalog.add_custom_item(item)
                self.refresh_cards()
            else:
                QMessageBox.warning(self, "提示", "请填写完整的模型名称和下载直链 URL。")

    def _on_refresh_cache(self) -> None:
        self.catalog.save()
        self.refresh_cards()
        QMessageBox.information(self, "已刷新", "模型市场本地缓存已刷新并重新计算当前硬件适配状态。")

    def _start_download(self, m: MarketModelItem) -> None:
        src_enum = ModelSource(m.source) if m.source in {s.value for s in ModelSource} else ModelSource.CUSTOM
        root = Path(self.config.download_dir)
        active_statuses = (
            DownloadStatus.QUEUED,
            DownloadStatus.DOWNLOADING,
            DownloadStatus.PAUSED,
            DownloadStatus.VERIFYING,
        )

        def make_task(filename: str, url: str, sha: Optional[str], fallbacks: list) -> DownloadTask:
            return DownloadTask(
                task_id="_probe",
                url=url,
                source=src_enum,
                author=m.author,
                model_name=m.name,
                quant_version=m.quant_type,
                filename=filename,
                expected_sha256=sha,
                fallbacks=list(fallbacks),
            )

        candidates: list[tuple[DownloadTask, float]] = [
            (make_task(m.filename, m.download_url, m.sha256, m.fallbacks), m.size_gb)
        ]
        if m.mmproj_url and m.mmproj_filename:
            candidates.append(
                (
                    make_task(m.mmproj_filename, m.mmproj_url, m.mmproj_sha256, m.mmproj_fallbacks),
                    m.mmproj_size_gb,
                )
            )

        needed: list[tuple[DownloadTask, float]] = []
        existing_targets = {
            existing.target_path(root)
            for existing in self.download_mgr.tasks.values()
            if existing.status in active_statuses
        }
        already_present: list[Path] = []
        for task, size_gb in candidates:
            target = task.target_path(root)
            if target.exists() and target.stat().st_size > 0:
                already_present.append(target)
                continue
            if target in existing_targets:
                continue
            needed.append((task, size_gb))
        if not needed:
            if already_present:
                QMessageBox.information(self, "模型已存在", f"该模型文件已下载到本地：\n{already_present[0]}")
            else:
                QMessageBox.information(self, "已在下载", "该模型已在下载队列中，无需重复添加。")
            return

        est_bytes = int(sum(size for _task, size in needed) * (1024 ** 3))
        pre = self.download_mgr.preflight_check(est_bytes, assumed_bandwidth_mbps=40.0)
        if not pre["disk_ok"]:
            QMessageBox.critical(
                self,
                "空间不足 · 已阻断下载",
                f"{pre['message']}\n\n请前往「系统与代理设置」更换剩余空间充足的模型保存目录。",
            )
            return

        eta_min = float(pre["estimated_seconds"]) / 60.0
        source_line = f"下载源：{m.source}" + (
            f"  |  备用源 {len(m.fallbacks)} 个（开始前测速选快源，失败自动切换）" if m.fallbacks else ""
        )
        files_lines = []
        for task, _size in needed:
            note = "（视觉投影；没有它图片输入不可用）" if "mmproj" in task.filename.lower() else ""
            files_lines.append(f"- {task.filename}{note}")
        extra_note = "\n".join(files_lines)
        reply = QMessageBox.question(
            self,
            "下载前预检确认",
            (
                f"即将下载：{m.name} ({m.quant_type})\n"
                f"{extra_note}\n"
                f"预估总大小：{sum(size for _task, size in needed):.2f} GB  |  目标盘剩余：{pre['free_space_gb']:.2f} GB\n"
                f"预计耗时：约 {eta_min:.1f} 分钟（按 40 Mbps 估算）\n"
                f"{source_line}\n"
                f"保存路径：{self.config.download_dir}\\{m.author}\\{m.name}\\{m.quant_type}\n\n"
                "是否立即加入下载队列？"
            ),
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        for index, (task, _size) in enumerate(needed):
            suffix = "_mmproj" if "mmproj" in task.filename.lower() else ""
            task.task_id = f"{m.model_id}{suffix}_{len(self._workers) + index + 1}"
            self._add_queue_row(task)
            self._start_download_worker(task)

    def _start_download_worker(self, task: DownloadTask) -> None:
        worker = _DownloadWorker(self.download_mgr, task)
        self._wire_worker(worker)
        self._workers[task.task_id] = worker
        worker.start()

    def _wire_worker(self, worker: _DownloadWorker) -> None:
        worker.progress_sig.connect(self._on_dl_progress)
        worker.finished_sig.connect(self._on_dl_finished)
        worker.failed_sig.connect(self._on_dl_failed)
        worker.paused_sig.connect(self._on_dl_paused)
        worker.cancelled_sig.connect(self._on_dl_cancelled)

    def _add_queue_row(self, task: DownloadTask) -> None:
        # 队列行整体走 Kit：浮起层面板 + Kit 文字层级 + Kit 按钮，不再手写颜色。
        row = QFrame()
        row.setObjectName("Raised")
        h = QHBoxLayout(row)
        h.setContentsMargins(10, 6, 10, 6)
        h.setSpacing(10)
        label_text = f"{task.model_name} ({task.quant_version})"
        if "mmproj" in task.filename.lower():
            label_text += " · 视觉投影"
        lbl = components.label(label_text, kind="Body")
        bar = QProgressBar()
        bar.setRange(0, 100)
        bar.setValue(0)
        info = components.label("连接中...", kind="Hint")
        pause_btn = components.button("暂停", kind="ghost")
        cancel_btn = components.button("取消", kind="ghost")

        def _toggle_pause() -> None:
            if pause_btn.text() == "暂停":
                self._resume_pending.discard(task.task_id)
                self.download_mgr.pause(task.task_id)
                pause_btn.setText("继续")
                info.setText("正在暂停（保留分片）...")
            else:
                self.download_mgr.resume(task.task_id)
                pause_btn.setText("暂停")
                info.setText("正在继续下载...")
                old_worker = self._workers.get(task.task_id)
                if old_worker is not None and old_worker.isRunning():
                    # 等旧线程确认暂停退出后再起新线程；否则可能刚好错过暂停检查，
                    # 既不继续下载也没人接手。旧线程若自行继续/完成也安全。
                    self._resume_pending.add(task.task_id)
                    return
                self._start_download_worker(task)

        def _cancel() -> None:
            self._resume_pending.discard(task.task_id)
            self.download_mgr.cancel(task.task_id)
            info.setText("正在取消并清理残片...")
            pause_btn.setEnabled(False)
            cancel_btn.setEnabled(False)

        pause_btn.clicked.connect(_toggle_pause)
        cancel_btn.clicked.connect(_cancel)

        h.addWidget(lbl, stretch=2)
        h.addWidget(bar, stretch=2)
        h.addWidget(info, stretch=2)
        h.addWidget(pause_btn)
        h.addWidget(cancel_btn)
        self.queue_list_layout.addWidget(row)
        self._queue_widgets[task.task_id] = {
            "bar": bar,
            "info": info,
            "label": lbl,
            "pause": pause_btn,
            "cancel": cancel_btn,
        }
        self.queue_count_lbl.setText(f"队列任务数：{len(self._queue_widgets)}")

    def _on_dl_progress(self, p: DownloadProgress) -> None:
        w = self._queue_widgets.get(p.task_id)
        if not w:
            return
        w["bar"].setValue(int(p.percent))
        task = self.download_mgr.tasks.get(p.task_id)
        if task is not None and "label" in w:
            label = f"{task.model_name} ({task.quant_version})"
            if "mmproj" in task.filename.lower():
                label += " · 视觉投影"
            label += f" · {task.source.value}"
            w["label"].setText(label)
        spd_mb = p.instant_speed_bps / (1024 * 1024)
        dl_mb = p.downloaded_bytes / (1024 * 1024)
        tot_mb = p.total_bytes / (1024 * 1024)
        eta = f"{p.eta_seconds:.0f}s" if p.eta_seconds is not None else "--"
        w["info"].setText(f"{p.percent:.1f}% | {dl_mb:.1f}/{tot_mb:.1f} MB | {spd_mb:.2f} MB/s | 剩余 {eta}")

    def _on_dl_finished(self, task_id: str, out_path: str) -> None:
        self._resume_pending.discard(task_id)
        w = self._queue_widgets.get(task_id)
        if w:
            w["bar"].setValue(100)
            w["info"].setText("已完成并入库")
            w["pause"].setEnabled(False)
            w["cancel"].setEnabled(False)
        self.on_download_completed()

    def _on_dl_paused(self, task_id: str) -> None:
        w = self._queue_widgets.get(task_id)
        if not w:
            return
        task = self.download_mgr.tasks.get(task_id)
        if task is not None and task.status == DownloadStatus.CANCELLED:
            self._resume_pending.discard(task_id)
            w["info"].setText("已取消并清理残片")
            w["pause"].setEnabled(False)
            w["cancel"].setEnabled(False)
            return
        if task_id in self._resume_pending:
            # 用户已点“继续”，旧线程这时才真正退出：现在安全地重新起线程
            self._resume_pending.discard(task_id)
            self.download_mgr.resume(task_id)
            w["pause"].setText("暂停")
            w["info"].setText("正在继续下载...")
            if task is not None:
                self._start_download_worker(task)
            return
        w["info"].setText("已暂停（保留分片，点“继续”恢复）")
        w["pause"].setText("继续")

    def _on_dl_cancelled(self, task_id: str) -> None:
        self._resume_pending.discard(task_id)
        w = self._queue_widgets.get(task_id)
        if w:
            w["info"].setText("已取消并清理残片")
            w["pause"].setEnabled(False)
            w["cancel"].setEnabled(False)

    def _on_dl_failed(self, task_id: str, err: str) -> None:
        self._resume_pending.discard(task_id)
        w = self._queue_widgets.get(task_id)
        if w:
            w["info"].setText(f"失败：{err[:45]}")
        hint = ""
        low = err.lower()
        if any(k in low for k in ("timed out", "timeout", "403", "404", "connection", "ssl", "proxy", "refused", "urlopen")):
            hint = "\n\n如访问 Hugging Face 受限，请到「系统与代理设置」中为 Hugging Face 单独配置代理。"
        QMessageBox.warning(
            self,
            "下载提示",
            f"任务未能完成：{err}{hint}",
        )
