"""PerchLM PySide6 深色现代桌面端主窗口。

将 6 大核心功能页面全部接入 core/ 业务引擎：
1. 首页 · 模型市场与多任务分片下载队列
2. 本地模型库、标签收藏、离线包导出与推理调度
3. 内置流式对话、多模态上传、场景提示词与双模型并排对比
4. GGUF 可视化量化转换
5. 实时资源监控（GPU / 显存 / CPU / 内存 / 磁盘 / token/s 曲线）
6. 系统与分源独立代理设置
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Optional

from perchlm.core.config import (
    APP_VERSION,
    DEFAULT_APP_HOME,
    AppConfig,
    migrate_legacy_home,
    resolve_backend_path,
    resource_root,
)
from perchlm.core.hardware import (
    HardwareDetector,
    HardwareProfile,
    HardwareRecommendationEngine,
    RecommendationCard,
)
from perchlm.core.inference import (
    InferenceScheduler,
    adapt_card_to_runtime_backend,
    cleanup_orphan_llama_servers,
    probe_llama_devices,
)
from perchlm.ui.layout_utils import fit_window_to_screen, make_scrollable
from perchlm.ui import icons_pkg
from perchlm.ui import kit_ui as components
from .components import NavItem, label as kit_label
from .theme import T, qss


def kit_stylesheet() -> str:
    """应用 Kit 全局样式，但去掉 `* { font-family: ... }` 这一条声明。

    Kit `qss()` 里写死了字体族；Windows 上只要字体族被显式指定（QSS 或单值 setFont），
    Qt 就不做逐字形回退，`▾ / ▸ / ▶` 会渲染成豆腐块。启动时应用字体已用
    `QFont.setFamilies([...])` 设成带回退链的族，这里只去掉这条声明，其余 Kit 样式原样保留。
    """
    return qss().replace(f"font-family:{T.font};", "")





class KitNav:
    """把 Kit 的 NavItem 按钮列包装成旧代码使用的 QListWidget 风格接口。"""

    def __init__(self, buttons, on_change=None):
        from PySide6.QtCore import QObject, Signal

        class _Emitter(QObject):
            currentRowChanged = Signal(int)

        self._buttons = buttons
        self._on_change = on_change
        self._row = -1
        self._emitter = _Emitter()
        self.currentRowChanged = self._emitter.currentRowChanged
        self._container = buttons[0].parentWidget() if buttons else None

    def width(self) -> int:
        return self._container.width() if self._container is not None else T.nav_w

    def isVisible(self) -> bool:
        return bool(self._container is not None and self._container.isVisible())

    def count(self):
        return len(self._buttons)

    def currentRow(self):
        return self._row

    def setCurrentRow(self, row):
        row = max(0, min(int(row), len(self._buttons) - 1))
        if row == self._row:
            return
        self._row = row
        for index, button in enumerate(self._buttons):
            try:
                button.set_active(index == row)
            except Exception:
                pass
        if callable(self._on_change):
            self._on_change(row)
        self._emitter.currentRowChanged.emit(row)


def launch_desktop_app() -> int:
    migrate_legacy_home()
    try:
        from PySide6.QtCore import QSize, Qt, QTimer
        from PySide6.QtGui import QFont, QIcon, QPixmap
        from PySide6.QtWidgets import (
            QApplication,
            QCheckBox,
            QFrame,
            QGridLayout,
            QHBoxLayout,
            QLabel,
            QListWidget,
            QMainWindow,
            QMessageBox,
            QPushButton,
            QStackedWidget,
            QVBoxLayout,
            QWidget,
        )
    except ImportError as exc:
        raise SystemExit(
            "未安装 PySide6，请先运行 `pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple`。"
        ) from exc

    from perchlm.core.extension_center import ExtensionCenter
    from perchlm.ui.pages.chat_page import ChatPage
    from perchlm.ui.pages.extensions_page import ExtensionsPage
    from perchlm.ui.pages.guide_page import GuidePage
    from perchlm.ui.pages.library_page import LibraryPage
    from perchlm.ui.pages.market_page import MarketPage
    from perchlm.ui.pages.monitor_page import MonitorPage
    from perchlm.ui.pages.quantize_page import QuantizePage
    from perchlm.ui.pages.settings_page import SettingsPage

    class PerchLMWindow(QMainWindow):
        def __init__(self, app_inst: QApplication) -> None:
            super().__init__()
            self.app_inst = app_inst
            self.setWindowTitle(f"PerchLM（栖木）— 本地模型工作台（v{APP_VERSION}）")
            # 按当前屏幕可用区限幅并居中：小屏/高缩放下不能把系统标题栏（关闭/最小化）顶出屏幕。
            fit_window_to_screen(self, 1320, 840, 960, 600)

            self.config = AppConfig.load()
            # 上次若被强制结束，llama-server 子进程可能还占着端口/显存；启动时先清掉
            # 本机配置 api_key 对应的孤儿服务，再检测硬件（否则会误判成低显存/低上下文）。
            try:
                self.orphan_cleanup_pids = cleanup_orphan_llama_servers(self.config.api_key)
            except Exception:
                self.orphan_cleanup_pids = []
            self.detector = HardwareDetector()
            self.engine = HardwareRecommendationEngine()
            self.scheduler = InferenceScheduler()
            self.current_profile: Optional[HardwareProfile] = None
            self.current_card: Optional[RecommendationCard] = None

            self._init_ui()
            self._refresh_hardware()

        def _init_ui(self) -> None:
            root = QWidget()
            root.setObjectName("Root")
            self.setCentralWidget(root)
            main_layout = QHBoxLayout(root)
            main_layout.setContentsMargins(0, 0, 0, 0)
            main_layout.setSpacing(0)

            # ---- 左侧导航（UI Kit：232px NavItem + 透明品牌图标） ----
            nav_col = QFrame()
            nav_col.setObjectName("Nav")
            nav_col.setFixedWidth(T.nav_w)
            nav_box = QVBoxLayout(nav_col)
            nav_box.setContentsMargins(14, 18, 14, 14)
            nav_box.setSpacing(4)

            brand = QHBoxLayout()
            brand.setSpacing(10)
            logo = QLabel()
            logo_path = resource_root() / "assets" / "perchlm-icon-transparent.png"
            if logo_path.is_file():
                logo.setPixmap(QPixmap(str(logo_path)).scaled(34, 34, Qt.KeepAspectRatio, Qt.SmoothTransformation))
            brand_col = QVBoxLayout()
            brand_col.setContentsMargins(0, 0, 0, 0)
            brand_col.setSpacing(0)
            brand_col.addWidget(kit_label("PerchLM", "CardTitle"))
            brand_col.addWidget(kit_label("本地模型工作台", "Faint"))
            brand.addWidget(logo)
            brand.addLayout(brand_col, 1)
            nav_box.addLayout(brand)
            nav_box.addSpacing(14)

            nav_titles = [
                "首页 · 模型市场", "本地模型库", "对话与双模型对比", "GGUF 量化转换",
                "实时资源监控", "扩展中心", "系统与代理设置", "入门指南",
            ]
            nav_icons = ["market", "library", "chat", "quant", "monitor", "ext", "settings", "guide"]
            nav_buttons = []
            for index, (title, icon_name) in enumerate(zip(nav_titles, nav_icons)):
                button = NavItem(icon_name, title)
                button.clicked.connect(lambda _=False, i=index: self.nav.setCurrentRow(i))
                nav_buttons.append(button)
                nav_box.addWidget(button)
            self.nav = KitNav(nav_buttons)
            nav_box.addStretch(1)

            self.mode_toggle = QCheckBox("高级模式")
            self.mode_toggle.setToolTip("显示底层命令、原始日志与硬件调优参数")
            self.mode_toggle.setChecked(self.config.advanced_mode)
            self.mode_toggle.toggled.connect(self._on_mode_toggled)
            nav_box.addWidget(self.mode_toggle)
            nav_box.addWidget(kit_label(f"v{APP_VERSION} · 本地离线运行", "Faint"))
            main_layout.addWidget(nav_col)

            right = QWidget()
            right.setObjectName("PageSurface")
            right_layout = QVBoxLayout(right)
            right_layout.setContentsMargins(24, 18, 24, 18)
            right_layout.setSpacing(14)

            # 全局硬件概览条（一句话结论 + 当前状态；详细参数只在高级模式）
            hw_card = QFrame()
            hw_card.setObjectName("HardwareCard")
            hw_layout = QHBoxLayout(hw_card)
            hw_layout.setContentsMargins(16, 12, 16, 12)
            hw_layout.setSpacing(12)
            hw_text = QVBoxLayout()
            hw_text.setContentsMargins(0, 0, 0, 0)
            hw_text.setSpacing(2)
            self.hw_summary = components.label("正在本地检测硬件配置...", kind="CardTitle", wrap=True)
            self.hw_status_hint = components.label("", kind="Hint", wrap=True)
            self.hw_advanced = components.label("", kind="Hint", wrap=True)
            self.hw_advanced.setVisible(self.config.advanced_mode)
            hw_text.addWidget(self.hw_summary)
            hw_text.addWidget(self.hw_status_hint)
            hw_text.addWidget(self.hw_advanced)
            hw_layout.addLayout(hw_text, 1)
            self.recheck_btn = components.button("重新检测硬件", kind="ghost", icon_name="refresh")
            self.recheck_btn.clicked.connect(self._refresh_hardware)
            self.recheck_btn.setVisible(self.config.advanced_mode)
            hw_layout.addWidget(self.recheck_btn, 0, Qt.AlignmentFlag.AlignTop)
            right_layout.addWidget(hw_card)
            hw_card.setVisible(False)  # 硬件一句话已迁到对话页 Kit HardwarePill
            right_layout.addWidget(hw_card)
            hw_card.setVisible(False)  # 硬件一句话已迁到对话页 Kit HardwarePill

            # 6 大真实交互功能页面 + 扩展中心
            self.pages = QStackedWidget()
            self.extension_center = ExtensionCenter()
            self.chat_page = ChatPage(
                config=self.config,
                get_profile=lambda: self.current_profile,
                hw_engine=self.engine,
                extension_center=self.extension_center,
            )
            self.library_page = LibraryPage(
                config=self.config,
                scheduler=self.scheduler,
                get_card=lambda: self.current_card,
            on_api_status_changed=lambda url, key: (
                self.chat_page.set_api_endpoint(url, key),
                self.monitor_page.set_model_running(bool(url)),
            ),
            on_active_model_changed=self.chat_page.set_active_model_path,
            is_chat_busy=lambda: self.chat_page.is_busy(),
            get_profile=lambda: self.current_profile,
        )
            # 对话页输入框上方的模型快速切换下拉框
            self.chat_page.bind_model_switcher(
                self.library_page.list_models_for_switcher,
                self.library_page.start_model_by_path,
            )
            # 模型索引变化（扫描/下载/删除）后刷新对话页的模型选择器
            self.library_page.models_changed.connect(self.chat_page.refresh_model_list)
            self.market_page = MarketPage(
                config=self.config,
                get_profile=lambda: self.current_profile,
                on_download_completed=self.library_page.scan_and_refresh,
                on_set_current_model=self.library_page.start_model_by_path,
            )
            self.quantize_page = QuantizePage(
                config=self.config,
                get_profile=lambda: self.current_profile,
                on_quantize_completed=self.library_page.scan_and_refresh,
            )
            self.monitor_page = MonitorPage()
            self.chat_page.token_speed_sig.connect(self.monitor_page.push_token_speed)
            self.chat_page.inference_metrics_sig.connect(self.monitor_page.push_inference_metrics)
            self.extensions_page = ExtensionsPage(
                self.extension_center,
                model_endpoint_provider=lambda: (
                    self.chat_page.endpoint_in.text().strip(),
                    self.chat_page.api_key,
                ),
                app_config=self.config,
                local_model_list_provider=self.library_page.list_models_for_switcher,
                active_model_path_provider=lambda: str(
                    self.chat_page.model_cb.currentData() or ""
                ),
            )
            self.settings_page = SettingsPage(
                config=self.config,
                on_config_saved=self._on_config_saved,
                on_open_classifier_eval=self.chat_page.open_optimization_dialog,
            )
            self.guide_page = GuidePage()

            # 每个页面包一层滚动区：窗口能放下时不滚动，放不下时可滚到，绝不裁切。
            for page in (
                self.market_page,
                self.library_page,
                self.chat_page,
                self.quantize_page,
                self.monitor_page,
                self.extensions_page,
                self.settings_page,
                self.guide_page,
            ):
                self.pages.addWidget(make_scrollable(page))

            self.nav.currentRowChanged.connect(self.pages.setCurrentIndex)
            # 入门指南：四步进度接真实状态，按钮跳对应页面
            self.guide_page.set_nav_callback(self.nav.setCurrentRow)
            self.guide_page.set_status_provider(self._guide_status)
            # 对话页：没有本地模型时引导去模型市场
            self.chat_page.set_nav_callback(self.nav.setCurrentRow)
            right_layout.addWidget(self.pages, stretch=1)
            main_layout.addWidget(right, stretch=1)
            self.chat_page.set_advanced_mode(bool(self.config.advanced_mode))

        def _maybe_show_first_run(self) -> None:
            marker = DEFAULT_APP_HOME / ".welcome_shown"
            if marker.exists():
                return
            try:
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.write_text("1", encoding="utf-8")
            except OSError:
                pass
            QMessageBox.information(
                self,
                "欢迎使用 PerchLM（栖木）",
                "快速上手：\n"
                "1. 首页 · 模型市场下载 GGUF 模型（首次需要联网）。\n"
                "2. 本地模型库选择模型并启动。\n"
                "3. 对话页聊天；需要本地资料时，在扩展中心 → 知识库/RAG 导入文档，"
                "回到输入区勾选“本地知识库”再提问。\n"
                "4. 扩展中心还提供插件、MCP（部分实验）、智能体（实验）和手动更新。\n\n"
                "本程序免费、无遥测；当前未签名，首次运行可能触发 SmartScreen。\n"
                "想了解每个功能？点右上角“入门指南”或左侧“入门指南”：有简明版和详细版。\n"
                "已知限制与验证状态可在“更新与平台”页打开扩展文档目录查看。",
            )

        def _on_mode_toggled(self, checked: bool) -> None:
            self.config.advanced_mode = checked
            self.config.save()
            self.hw_advanced.setVisible(checked)
            self.recheck_btn.setVisible(checked)
            self.library_page.set_advanced_mode(checked)
            self.chat_page.set_advanced_mode(checked)

        def _on_config_saved(self, new_cfg: AppConfig) -> None:
            self.config = new_cfg
            self.app_inst.setStyleSheet(kit_stylesheet())
            self.market_page.reload_config(new_cfg)
            self.library_page.config = new_cfg
            self.library_page.scan_and_refresh()
            self.library_page.refresh_backends()
            self.quantize_page.config = new_cfg
            self.chat_page.config = new_cfg
            self.chat_page.set_advanced_mode(bool(new_cfg.advanced_mode))

        def _refresh_hardware(self) -> None:
            self.current_profile = self.detector.collect(
                target_model_dir=self.config.model_root or self.config.download_dir
            )
            self.current_card = self.engine.recommend(self.current_profile)
            devices = probe_llama_devices(resolve_backend_path(self.config.llama_server_path))
            self.current_card = adapt_card_to_runtime_backend(self.current_card, devices)
            gpu = self.current_profile.get_primary_gpu()
            gpu_desc = f"{gpu.name} ({gpu.free_vram_gb:.1f}/{gpu.total_vram_gb:.1f} GB)" if gpu else "核显/纯 CPU"
            alerts_text = (
                " | 告警：" + "；".join(a.title for a in self.current_card.alerts)
                if self.current_card.alerts
                else " | 硬件状态正常"
            )
            detailed = (
                f"主设备：{gpu_desc}  |  推荐参数量：{self.current_card.param_range}  |  "
                f"推荐量化：{'/'.join(self.current_card.quant_levels) or '无'}  |  "
                f"优先后端：{' > '.join(self.current_card.backend_priority)}  |  "
                f"安全上下文：{self.current_card.recommended_context_range}{alerts_text}"
            )
            alerts = list(self.current_card.alerts or [])
            range_text = str(self.current_card.param_range or "")
            _gpu = self.current_profile.get_primary_gpu()
            _shared = not bool(_gpu and _gpu.is_dedicated)
            if range_text.startswith("1B"):
                if _shared:
                    self.hw_summary.setText(f"你的电脑使用共享内存，可以流畅运行 {range_text} 模型 · 按系统内存估算")
                else:
                    self.hw_summary.setText(f"你的电脑可以流畅运行 {range_text} 模型 · 硬件正常")
            elif "可运行" in range_text:
                self.hw_summary.setText(
                    f"你的电脑使用共享内存，{range_text} · 按系统内存估算" if _shared
                    else f"你的电脑{range_text} · 硬件正常"
                )
            else:
                self.hw_summary.setText("这台电脑暂不推荐运行本地大模型 · 可点右上角高级模式查看硬件详情")
            # 空闲显存只用于当前状态提示，不参与上面的推荐等级。
            from perchlm.core.hardware import vram_status_hint
            self.hw_status_hint.setText(vram_status_hint(self.current_profile))
            try:
                self.chat_page.set_hardware_summary(self.hw_summary.text())
            except Exception:
                pass
            self.hw_advanced.setText(
                detailed + f" | [高级参数] 模式={self.current_card.device_mode} | -ngl=自动（启动时按所选模型计算） | "
                f"-c={self.current_card.max_context} | 空闲内存={self.current_profile.free_ram_gb}GB / "
                f"总内存={self.current_profile.total_ram_gb}GB | CPU={self.current_profile.cpu_logical_threads}线程"
            )
            self.hw_advanced.setVisible(bool(self.config.advanced_mode))
            self.recheck_btn.setVisible(bool(self.config.advanced_mode))
            self.market_page.refresh_cards()
            self.guide_page.refresh_steps()
            # Kit 硬件一句话：点一下重新检测（与「重新检测硬件」按钮同一入口）
            pill = getattr(self.chat_page, "hw_pill", None)
            if pill is not None and not getattr(pill, "_perchlm_wired", False):
                try:
                    pill.clicked.connect(self._refresh_hardware)
                    pill.setToolTip("点一下重新检测硬件")
                    pill._perchlm_wired = True
                except Exception:
                    pass

        def _guide_status(self) -> dict:
            """入门指南四步的真实状态（读不到就退回未完成，不伪造）。"""
            try:
                models = len(self.library_page.repo.records)
            except Exception:
                models = 0
            try:
                sessions = len(self.chat_page.sessions)
            except Exception:
                sessions = 0
            try:
                exports = DEFAULT_APP_HOME / "exports"
                files = len([p for p in exports.glob("*") if p.is_file()]) if exports.is_dir() else 0
            except Exception:
                files = 0
            return {
                "models": models,
                "hardware": self.current_card is not None,
                "sessions": sessions,
                "files": files,
            }

        def closeEvent(self, event) -> None:  # noqa: N802
            self.scheduler.stop()
            try:
                self.extensions_page.shutdown_agent()
            except Exception:
                pass
            try:
                self.chat_page.shutdown_arena()
            except Exception:
                pass
            try:
                self.extension_center.shutdown()
            except Exception:
                pass
            try:
                self.chat_page.commit_current_ui()
                self.chat_page.save_sessions()
            except Exception:
                pass
            super().closeEvent(event)

    app = QApplication(sys.argv)
    app.setApplicationName("PerchLM")
    app.setApplicationDisplayName("PerchLM（栖木）")
    app.setOrganizationName("PerchLM")
    icon_path = resource_root() / "PerchLM.ico"
    app_icon = QIcon(str(icon_path)) if icon_path.exists() else QIcon()
    if not app_icon.isNull():
        app.setWindowIcon(app_icon)
    cfg = AppConfig.load()
    # 保证中文字体在窗口构建前就可用（否则输入框等控件会退化成方块字形）
    from PySide6.QtGui import QFontDatabase
    for _font_file in (r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\seguiemj.ttf", r"C:\Windows\Fonts\seguisym.ttf"):
        try:
            if Path(_font_file).is_file():
                QFontDatabase.addApplicationFont(_font_file)
        except Exception:
            pass
    _available = set(QFontDatabase.families())
    _ui_family = next(
        (name for name in ("Microsoft YaHei UI", "Microsoft YaHei", "SimHei", "Segoe UI") if name in _available),
        "Microsoft YaHei",
    )
    # 应用字体带字形回退链：单一字体族缺 ▾/▸/▶ 时由 Segoe UI Symbol/Emoji 兜底（实测有效）
    _app_font = QFont(_ui_family, int(cfg.font_size or 13))
    _app_font.setFamilies([_ui_family, "Segoe UI Symbol", "Segoe UI Emoji"])
    app.setFont(_app_font)
    app.setStyleSheet(kit_stylesheet())
    win = PerchLMWindow(app)
    if not app_icon.isNull():
        win.setWindowIcon(app_icon)
    win.show()
    QTimer.singleShot(700, win._maybe_show_first_run)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(launch_desktop_app())
