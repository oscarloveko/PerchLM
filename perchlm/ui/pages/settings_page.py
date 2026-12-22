"""页面 6：系统与分源代理设置（2.7、4.7、4.8、4.9 节）。

版式对齐 UI Kit 参考图（06-settings）：页眉下是若干 `QFrame#Card` 分组卡，
卡内第一行是 SectionTitle 组名；开关项用 Kit `SwitchRow`（标题 + 一行 Faint 说明 + 右侧开关），
纯输入项是一行标题 + 右侧 QLineEdit / QSpinBox。
控件属性名与配置读写逻辑与改造前保持一致，真实配置仍写回 AppConfig。
"""

from __future__ import annotations

from typing import Callable, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from perchlm.core.config import AppConfig, new_api_key
from perchlm.core.model_capabilities import OllamaAdapter
from perchlm.ui import kit_ui as components
from perchlm.ui.components import SwitchRow

#: 卡片内“标题列”宽度：让同组各行的输入控件左边缘对齐（参考图的分组卡排布）
_TITLE_W = 230
#: 数字类小控件宽度：只占自身宽度并靠右，不被拉满整行
_SPIN_W = 120


class SettingsPage(QWidget):
    """可持久化的系统设置面板。"""

    def __init__(
        self,
        config: AppConfig,
        on_config_saved: Callable[[AppConfig], None],
        on_open_classifier_eval: Optional[Callable[[], None]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.config = config
        self.on_config_saved = on_config_saved
        self.on_open_classifier_eval = on_open_classifier_eval
        self._init_ui()
        self._load_into_form()

    # ------------------------------------------------ 版式小工具
    def _group(self, parent: QVBoxLayout, title: str) -> components.Card:
        """分组卡：`QFrame#Card`，卡内第一行是 SectionTitle 组名。"""
        card = components.Card(padding=16)
        card.body.setSpacing(12)
        card.add(components.label(title, kind="SectionLabel"))
        parent.addWidget(card)
        return card

    @staticmethod
    def _title_col(title: str, desc: str = "") -> QWidget:
        """左侧标题列：标题（Body）+ 可选一行灰色说明（Faint）。"""
        box = QWidget()
        col = QVBoxLayout(box)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(2)
        col.addWidget(components.label(title, kind="Body", wrap=True))
        if desc:
            col.addWidget(components.label(desc, kind="Hint", wrap=True))
        box.setFixedWidth(_TITLE_W)
        return box

    def _row(self, card: components.Card, title: str, control: QWidget, desc: str = "",
             *, fill: bool = True, top: bool = False) -> None:
        """一行输入项：左边标题 + 右边控件（fill=False 时控件只占自身宽度并靠右）。

        `top=True` 时标题顶对齐，用于右侧是多行输入框（QPlainTextEdit）的行。
        """
        holder = QWidget()
        h = QHBoxLayout(holder)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(12)
        align = Qt.AlignmentFlag.AlignTop if top else Qt.AlignmentFlag(0)
        h.addWidget(self._title_col(title, desc), 0, align)
        if fill:
            h.addWidget(control, 1)
        else:
            h.addStretch(1)
            h.addWidget(control)
        card.add(holder)

    def _switch(self, card: components.Card, title: str, desc: str = "",
                checked: bool = False) -> QCheckBox:
        """开关行：Kit `SwitchRow`；返回底层 QCheckBox 供原有读写逻辑沿用。"""
        row = SwitchRow(title, desc, checked)
        card.add(row)
        return row.switch

    def _btn_box(self, *buttons: QWidget) -> QWidget:
        """把若干按钮排成一行并靠左（用于卡片内的操作按钮）。"""
        holder = QWidget()
        h = QHBoxLayout(holder)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(8)
        for btn in buttons:
            h.addWidget(btn)
        h.addStretch(1)
        return holder

    def _file_row(self, edit: QLineEdit) -> QWidget:
        """路径输入 + 浏览按钮。"""
        holder = QWidget()
        row = QHBoxLayout(holder)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        btn = components.button("浏览", kind="ghost")
        btn.clicked.connect(lambda: self._pick_file(edit))
        row.addWidget(edit, 1)
        row.addWidget(btn)
        return holder

    def _spin(self, lo: int, hi: int, *, suffix: str = "", width: int = _SPIN_W) -> QSpinBox:
        sb = QSpinBox()
        sb.setRange(lo, hi)
        if suffix:
            sb.setSuffix(suffix)
        sb.setFixedWidth(width)
        return sb

    # ------------------------------------------------ 页面骨架
    def _init_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(*components.page_margins())
        outer.setSpacing(14)

        outer.addWidget(
            components.PageHeader(
                "系统与代理设置",
                "所有设置保存在本机，不上传；修改后点底部「保存设置并立即生效」。",
            )
        )

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget()
        bv = QVBoxLayout(body)
        bv.setContentsMargins(0, 0, 6, 0)
        bv.setSpacing(14)

        # 1. 界面
        self._build_appearance_card(bv)
        # 2. 下载与模型库
        self._build_download_card(bv)
        # 3. 网络代理（4.7）
        self._build_proxy_card(bv)
        # 4. 联网搜索（可选 SearXNG）
        self._build_search_card(bv)
        # 5. 推理后端与本地 API
        self._build_backend_card(bv)
        # 6. 运行时守护 · 备用模型 · 工作区安全
        self._build_guard_card(bv)
        # 7. 强模型兜底分类（可选）
        self._build_classifier_card(bv)
        # 8. 更新与日志
        self._build_about_card(bv)

        bv.addStretch(1)
        scroll.setWidget(body)
        outer.addWidget(scroll, stretch=1)

        # 底部保存栏（常驻，不随内容滚动）
        bar = QHBoxLayout()
        bar.setContentsMargins(0, 2, 0, 0)
        bar.addStretch()
        reset_btn = components.button("恢复默认设置", kind="ghost")
        reset_btn.clicked.connect(self._on_reset)
        save_btn = components.button("保存设置并立即生效", kind="primary")
        save_btn.clicked.connect(self._on_save)
        bar.addWidget(reset_btn)
        bar.addWidget(save_btn)
        outer.addLayout(bar)

    def _build_appearance_card(self, parent: QVBoxLayout) -> None:
        card = self._group(parent, "界面")
        self.font_sb = self._spin(11, 20, suffix=" px")
        self._row(card, "界面字体大小", self.font_sb, "全局字号，保存后立即生效。", fill=False)
        card.add(
            components.label(
                "当前版本固定使用深色主题；崩溃日志固定保存在 ~/.perchlm/logs/crash.log。",
                kind="Hint",
                wrap=True,
            )
        )

    def _build_download_card(self, parent: QVBoxLayout) -> None:
        card = self._group(parent, "下载与模型库")

        self.dl_dir_in = QLineEdit()
        dir_holder = QWidget()
        dir_row = QHBoxLayout(dir_holder)
        dir_row.setContentsMargins(0, 0, 0, 0)
        dir_row.setSpacing(8)
        pick_btn = components.button("选择目录", kind="ghost")
        pick_btn.clicked.connect(lambda: self._pick_dir(self.dl_dir_in))
        self.recommend_root_btn = components.button("推荐大盘", kind="ghost")
        self.recommend_root_btn.clicked.connect(self._apply_recommended_model_root)
        dir_row.addWidget(self.dl_dir_in, 1)
        dir_row.addWidget(pick_btn)
        dir_row.addWidget(self.recommend_root_btn)
        self._row(card, "默认模型保存根目录", dir_holder, "下载、缓存与量化同盘。")

        # 磁盘探测提示（原文案与两行格式不变，验证脚本读这里的文本）
        self.model_root_hint = components.label("", kind="Hint", wrap=True)
        card.add(self.model_root_hint)

        self.max_conc_sb = self._spin(1, 8)
        self.chunks_sb = self._spin(1, 16)
        self.chunk_mb_sb = self._spin(1, 64, suffix=" MB")
        self._row(card, "最大同时下载任务数", self.max_conc_sb, "同时下载的任务上限。", fill=False)
        self._row(card, "单任务并发分片数", self.chunks_sb, "单任务切几段并发拉取。", fill=False)
        self._row(card, "单分片大小", self.chunk_mb_sb, "越大越省请求，回退越慢。", fill=False)

    def _build_proxy_card(self, parent: QVBoxLayout) -> None:
        card = self._group(parent, "网络代理")

        self.global_px_cb = self._switch(
            card, "启用全局 HTTP/HTTPS 代理", "模型下载与联网搜索都走这个代理。"
        )

        self.global_px_in = QLineEdit()
        self.global_px_in.setPlaceholderText("例如：http://127.0.0.1:7890")
        self._row(card, "全局代理地址", self.global_px_in, "支持 http 与 socks5。")

        self.hf_px_in = QLineEdit()
        self.hf_px_in.setPlaceholderText("Hugging Face 独立代理（留空则遵循全局）")
        self._row(card, "Hugging Face 独立代理", self.hf_px_in, "留空则跟随全局代理。")

        self.ms_direct_cb = self._switch(
            card, "魔搭 ModelScope 强制直连", "不受全局代理影响。"
        )

    def _build_search_card(self, parent: QVBoxLayout) -> None:
        card = self._group(parent, "联网搜索")

        self.search_api_url_in = QLineEdit()
        self.search_api_url_in.setPlaceholderText(
            "SearXNG JSON 接口，如 https://searx.example.com/search（留空用内置 360/百度/Bing）"
        )
        self._row(card, "SearXNG JSON 接口", self.search_api_url_in, "填自建实例最稳。")

        self.search_api_key_in = QLineEdit()
        self.search_api_key_in.setPlaceholderText("可选 API Key（Authorization: Bearer）")
        self._row(card, "API Key", self.search_api_key_in, "留空则不发送认证头。")

        self.search_cache_sb = self._spin(0, 1440, suffix=" 分钟")
        self._row(card, "搜索缓存 TTL", self.search_cache_sb, "0 表示不缓存。", fill=False)

        self.search_allowed_edit = QPlainTextEdit()
        self.search_allowed_edit.setMaximumHeight(52)
        self.search_allowed_edit.setPlaceholderText("每行一个允许的域名（留空 = 不限制）")
        self._row(card, "仅允许的搜索域名", self.search_allowed_edit, "留空 = 不限制。", top=True)

        self.search_blocked_edit = QPlainTextEdit()
        self.search_blocked_edit.setMaximumHeight(52)
        self.search_blocked_edit.setPlaceholderText("每行一个屏蔽的域名")
        self._row(card, "屏蔽的搜索域名", self.search_blocked_edit, "优先于允许列表。", top=True)

        card.add(
            components.label(
                "推荐填自建/可信 SearXNG 的 JSON 接口，彻底不依赖搜索站点 HTML 结构；"
                "留空时自动使用 360 → 百度 → Bing RSS。",
                kind="Hint",
                wrap=True,
            )
        )
        card.add(
            components.label(
                "提示：360/百度/Bing RSS 是网页抓取兜底，不保证长期可用，也可能受搜索站点条款限制；"
                "正式公开使用建议配置自建 SearXNG 或官方搜索 API。",
                kind="WarnText",
                wrap=True,
            )
        )

    def _build_backend_card(self, parent: QVBoxLayout) -> None:
        card = self._group(parent, "推理后端与本地 API")

        self.llama_in = QLineEdit()
        self.quant_in = QLineEdit()
        self.ollama_in = QLineEdit()
        self.vllm_in = QLineEdit()
        self.custom_bk_in = QLineEdit()
        self._row(card, "llama.cpp（llama-server）", self._file_row(self.llama_in))
        self._row(card, "GGUF 量化工具（llama-quantize）", self._file_row(self.quant_in))
        self._row(card, "Ollama 可执行路径", self._file_row(self.ollama_in))
        self._row(card, "vLLM 可执行路径", self._file_row(self.vllm_in))
        self._row(card, "自定义后端路径", self._file_row(self.custom_bk_in))

        self.port_sb = self._spin(1024, 65535, width=140)
        self._row(card, "默认本地服务端口", self.port_sb, "本地 API 只绑定 127.0.0.1。", fill=False)

        self.apikey_in = QLineEdit()
        self._row(card, "自定义 API Key", self.apikey_in, "清空保存会自动重新生成。")

        self.ollama_url_in = QLineEdit()
        self.ollama_url_in.setPlaceholderText("例如 http://127.0.0.1:11434")
        self.ollama_test_btn = components.button("检测 Ollama（列出模型与上下文）", kind="ghost")
        self.ollama_test_btn.clicked.connect(self._on_test_ollama)
        ollama_holder = QWidget()
        ollama_row = QHBoxLayout(ollama_holder)
        ollama_row.setContentsMargins(0, 0, 0, 0)
        ollama_row.setSpacing(8)
        ollama_row.addWidget(self.ollama_url_in, 1)
        ollama_row.addWidget(self.ollama_test_btn)
        self._row(card, "Ollama 服务地址", ollama_holder, "列出本机模型与上下文。")

        card.add(
            components.label(
                "本地 API 只绑定 127.0.0.1。API Key 默认每台机器随机生成并保存在 config.json；"
                "外部程序要连接本地接口，请使用这里显示的 Key。",
                kind="Hint",
                wrap=True,
            )
        )

    def _build_guard_card(self, parent: QVBoxLayout) -> None:
        card = self._group(parent, "运行时守护 · 备用模型")

        self.watchdog_cb = self._switch(card, "启用运行时守护", "推理进程意外退出时自动重启。")

        self.watchdog_sb = self._spin(0, 10, suffix=" 次")
        self._row(card, "最大自动重启次数", self.watchdog_sb, "0 表示不自动重启。", fill=False)

        self.fallback_models_edit = QPlainTextEdit()
        self.fallback_models_edit.setMaximumHeight(70)
        self.fallback_models_edit.setPlaceholderText(
            "每行一个本机模型完整路径（.gguf）；主模型启动失败时按顺序尝试，不会自动下载"
        )
        self._row(card, "备用模型路径", self.fallback_models_edit, "按顺序尝试，不自动下载。", top=True)

        self.python_scan_cb = self._switch(
            card, "工作区 Python 脚本静态安全检查", "拒绝子进程 / 网络 / eval 等危险调用。"
        )

    def _build_classifier_card(self, parent: QVBoxLayout) -> None:
        card = self._group(parent, "强模型兜底分类（可选）")

        self.strong_cls_cb = self._switch(card, "启用强模型兜底分类", "本地判断不确定时交给强模型分类。")

        self.strong_url_in = QLineEdit()
        self.strong_url_in.setPlaceholderText("OpenAI 兼容接口地址，如 http://127.0.0.1:11434/v1")
        self._row(card, "接口地址", self.strong_url_in, "OpenAI 兼容 /v1 接口。")

        self.strong_key_in = QLineEdit()
        self.strong_key_in.setPlaceholderText("API Key（可留空）")
        self._row(card, "API Key", self.strong_key_in, "可留空。")

        self.strong_model_in = QLineEdit()
        self.strong_model_in.setPlaceholderText("强模型名称，如 qwen2.5:32b")
        self._row(card, "模型名称", self.strong_model_in)

        eval_btn = components.button("查看分类器状态 / 运行离线评测", kind="ghost")
        eval_btn.clicked.connect(self._on_open_classifier_eval)
        card.add(self._btn_box(eval_btn))

    def _build_about_card(self, parent: QVBoxLayout) -> None:
        card = self._group(parent, "更新与日志")
        card.add(
            components.label(
                "软件本体更新：请到“扩展中心 → 更新与平台”手动检查并下载；"
                "当前版本不会自动安装更新，也不会在启动时联网检查。",
                kind="Hint",
                wrap=True,
            )
        )
        card.add(
            components.label(
                f"配置文件位置：{AppConfig.config_path()}",
                kind="Hint",
                wrap=True,
            )
        )

    # ------------------------------------------------ 交互
    def _pick_dir(self, edit: QLineEdit) -> None:
        d = QFileDialog.getExistingDirectory(self, "选择目录", edit.text())
        if d:
            edit.setText(d)

    def _pick_file(self, edit: QLineEdit) -> None:
        f, _ = QFileDialog.getOpenFileName(self, "选择程序文件", edit.text())
        if f:
            edit.setText(f)

    def _on_open_classifier_eval(self) -> None:
        if self.on_open_classifier_eval is not None:
            self.on_open_classifier_eval()
        else:
            QMessageBox.information(self, "提示", "请先在对话页启动本地模型，再打开分类器离线评测。")

    @staticmethod
    def _lines(edit: QPlainTextEdit) -> list:
        return [line.strip() for line in edit.toPlainText().splitlines() if line.strip()]

    def _on_test_ollama(self) -> None:
        url = self.ollama_url_in.text().strip() or "http://127.0.0.1:11434"
        adapter = OllamaAdapter(url)
        ok, msg = adapter.health()
        if not ok:
            QMessageBox.warning(self, "Ollama", msg)
            return
        lines = [msg]
        for name in adapter.list_models()[:12]:
            caps = adapter.show_model(name)
            lines.append(f"• {name} — {caps.brief()}")
        QMessageBox.information(self, "Ollama", "\n".join(lines))

    def _refresh_model_root_hint(self) -> None:
        from perchlm.core.model_library import discover_disks, recommend_model_root

        try:
            disks = discover_disks()
            preferred = recommend_model_root()
            free_text = "；".join(
                f"{getattr(d, 'mountpoint', '') or getattr(d, 'device', '') or getattr(d, 'path', '')} "
                f"剩余 {d.free_bytes / (1024 ** 3):.1f} GB"
                for d in disks[:4]
            )
            self.model_root_hint.setText(
                f"已探测磁盘：{free_text or '未知'}\n推荐根目录：{preferred}（下载临时/缓存/量化同卷保存）"
            )
        except Exception as exc:  # noqa: BLE001
            self.model_root_hint.setText(f"磁盘探测失败：{exc}")

    def _apply_recommended_model_root(self) -> None:
        from perchlm.core.model_library import recommend_model_root

        self.dl_dir_in.setText(recommend_model_root())
        self._refresh_model_root_hint()

    # ------------------------------------------------ 配置读写
    def _load_into_form(self) -> None:
        c = self.config
        self.dl_dir_in.setText(c.model_root or c.download_dir)
        self._refresh_model_root_hint()
        self.max_conc_sb.setValue(c.max_concurrent_downloads)
        self.chunks_sb.setValue(c.chunks_per_download)
        self.chunk_mb_sb.setValue(c.chunk_size_mb)
        self.global_px_cb.setChecked(c.global_proxy_enabled)
        self.global_px_in.setText(c.global_proxy_url)
        self.hf_px_in.setText(c.hf_proxy_url)
        self.ms_direct_cb.setChecked(c.modelscope_direct)
        self.llama_in.setText(c.llama_server_path)
        self.quant_in.setText(c.llama_quantize_path)
        self.ollama_in.setText(c.ollama_path)
        self.vllm_in.setText(c.vllm_path)
        self.custom_bk_in.setText(c.custom_backend_path)
        self.port_sb.setValue(c.default_port)
        self.apikey_in.setText(c.api_key)
        self.strong_cls_cb.setChecked(c.strong_classifier_enabled)
        self.strong_url_in.setText(c.strong_classifier_base_url)
        self.strong_key_in.setText(c.strong_classifier_api_key)
        self.strong_model_in.setText(c.strong_classifier_model)
        self.search_api_url_in.setText(c.search_api_url)
        self.search_api_key_in.setText(c.search_api_key)
        self.watchdog_cb.setChecked(bool(c.watchdog_enabled))
        self.watchdog_sb.setValue(int(c.watchdog_max_restarts or 0))
        self.ollama_url_in.setText(c.ollama_base_url)
        self.fallback_models_edit.setPlainText("\n".join(c.fallback_model_paths or []))
        self.search_cache_sb.setValue(int(c.search_cache_ttl_minutes or 0))
        self.search_allowed_edit.setPlainText("\n".join(c.search_allowed_domains or []))
        self.search_blocked_edit.setPlainText("\n".join(c.search_blocked_domains or []))
        self.python_scan_cb.setChecked(bool(c.workspace_python_scan))
        self.font_sb.setValue(c.font_size)

    def _on_save(self) -> None:
        c = self.config
        root_text = self.dl_dir_in.text().strip()
        if root_text and root_text != (c.model_root or c.download_dir):
            try:
                from perchlm.core.model_library import ModelLibraryService

                svc = ModelLibraryService()
                svc.set_root(root_text)
                c.model_root = str(svc.root())
                c.model_root_initialized = True
                c.download_dir = str(svc.root() / "downloads")
            except Exception as exc:  # noqa: BLE001
                QMessageBox.warning(self, "模型库根目录", f"无法使用该目录：{exc}")
                return
        c.download_dir = c.download_dir or self.dl_dir_in.text().strip() or c.download_dir
        c.max_concurrent_downloads = self.max_conc_sb.value()
        c.chunks_per_download = self.chunks_sb.value()
        c.chunk_size_mb = self.chunk_mb_sb.value()
        c.global_proxy_enabled = self.global_px_cb.isChecked()
        c.global_proxy_url = self.global_px_in.text().strip()
        c.hf_proxy_url = self.hf_px_in.text().strip()
        c.modelscope_direct = self.ms_direct_cb.isChecked()
        c.llama_server_path = self.llama_in.text().strip()
        c.llama_quantize_path = self.quant_in.text().strip()
        c.ollama_path = self.ollama_in.text().strip()
        c.vllm_path = self.vllm_in.text().strip()
        c.custom_backend_path = self.custom_bk_in.text().strip()
        c.default_port = self.port_sb.value()
        c.api_key = self.apikey_in.text().strip() or new_api_key()
        c.strong_classifier_enabled = self.strong_cls_cb.isChecked()
        c.strong_classifier_base_url = self.strong_url_in.text().strip()
        c.strong_classifier_api_key = self.strong_key_in.text().strip()
        c.strong_classifier_model = self.strong_model_in.text().strip()
        c.search_api_url = self.search_api_url_in.text().strip()
        c.search_api_key = self.search_api_key_in.text().strip()
        c.watchdog_enabled = self.watchdog_cb.isChecked()
        c.watchdog_max_restarts = int(self.watchdog_sb.value())
        c.ollama_base_url = self.ollama_url_in.text().strip() or "http://127.0.0.1:11434"
        c.fallback_model_paths = self._lines(self.fallback_models_edit)
        c.search_cache_ttl_minutes = int(self.search_cache_sb.value())
        c.search_allowed_domains = self._lines(self.search_allowed_edit)
        c.search_blocked_domains = self._lines(self.search_blocked_edit)
        c.workspace_python_scan = self.python_scan_cb.isChecked()
        c.font_size = self.font_sb.value()
        c.save()
        self.on_config_saved(c)
        QMessageBox.information(self, "设置已保存", f"配置已保存至本地文件并立即生效：\n{AppConfig.config_path()}")

    def _on_reset(self) -> None:
        self.config = AppConfig()
        self._load_into_form()
