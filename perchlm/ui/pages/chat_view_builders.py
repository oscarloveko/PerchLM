"""聊天页视图构建 mixin：单模型输入/选项/文件栏与双模型并排视图。

从 chat_page.py 拆出，页面只保留事件处理与状态编排；方法仍通过 self 操作
ChatPage 的控件属性，行为与拆分前等价。
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QFrame, QGridLayout,
    QHBoxLayout, QLabel, QLineEdit, QListWidget, QMenu, QPlainTextEdit,
    QPushButton, QSpinBox, QSplitter, QTextBrowser, QTextEdit, QVBoxLayout,
    QSizePolicy, QWidget,
)

from perchlm.core.chat import BUILTIN_PROMPT_TEMPLATES
from perchlm.core.config import DEFAULT_APP_HOME
from perchlm.core.local_team import SIMPLE_ROLE_PRESETS
from perchlm.ui import kit_ui as components
from perchlm.ui.layout_utils import SizedScrollArea


class ChatViewBuildersMixin:
    #: Kit 空状态的四张示例卡：(标题, 说明, 填进输入框的提示词)
    _EXAMPLE_PROMPTS = (
        ("把资料整理成 Word 报告", "上传文档或粘贴内容，生成排版好的报告", "把下面的资料整理成一份 Word 报告：\n"),
        ("汇总 Excel 数据", "统计、透视并生成结论与图表说明", "汇总这份表格数据，给出统计结论和图表说明：\n"),
        ("联网查资料并标注来源", "搜索后给出来源的回答", "联网查一下这个问题，并标注来源："),
        ("解释一段代码", "逐段讲解，并指出潜在问题", "解释这段代码，并指出潜在问题：\n"),
    )

    def _on_example_prompt(self, prompt: str) -> None:
        """示例卡点击：只把提示词填进 Kit 输入卡片，发不发由用户决定。"""
        composer = getattr(self, "kit_composer", None)
        if composer is not None:
            composer.set_text(prompt)
            return
        self.prompt_input.setPlainText(prompt)

    def _build_single_chat_view(self) -> QWidget:
        splitter = QSplitter(Qt.Orientation.Horizontal)

        # 左栏：会话管理
        left = QFrame()
        left.setObjectName("Panel")
        left.setFixedWidth(224)
        lv = QVBoxLayout(left)
        lv.setContentsMargins(12, 12, 12, 12)
        lv.setSpacing(10)
        new_btn = QPushButton("＋ 新建对话")
        
        new_btn.clicked.connect(lambda: self._create_new_session(f"对话 {len(self.sessions) + 1}"))
        self.session_list = QListWidget()
        self.session_list.setObjectName("SessionList")
        # Kit 无列表组件：会话列表沿用控件，但用 Kit token 统一选中/悬停色（桥接，待 Kit 提供列表组件后替换）
        from perchlm.ui.theme import T as _KT
        self.session_list.setStyleSheet(
            f"QListWidget#SessionList{{background:transparent;border:none;outline:none;}}"
            f"QListWidget#SessionList::item{{padding:8px 10px;border-radius:8px;color:{_KT.text2};}}"
            f"QListWidget#SessionList::item:hover{{background:{_KT.raised};color:{_KT.text};}}"
            f"QListWidget#SessionList::item:selected{{background:{_KT.accent_soft};color:{_KT.text};}}"
        )
        self.session_list.currentRowChanged.connect(self._on_session_selected)
        # 会话栏减负：重命名/删除/导出/备份/导入收进“更多”菜单和右键菜单。
        self.session_menu = QMenu(left)
        self.session_menu.addAction("重命名", self._on_rename_session)
        self.session_menu.addAction("删除会话", self._on_delete_session)
        self.session_menu.addSeparator()
        self.session_menu.addAction("导出当前会话为 Markdown", lambda: self._export_session("md"))
        self.session_menu.addAction("导出当前会话为 TXT", lambda: self._export_session("txt"))
        self.session_menu.addSeparator()
        backup_action = self.session_menu.addAction("备份全部对话", self._export_all_sessions)
        backup_action.setToolTip("把所有会话导出为一个 JSON 文件，拷到新电脑后点“导入备份”恢复")
        import_action = self.session_menu.addAction("导入备份", self._import_sessions_backup)
        import_action.setToolTip("从备份 JSON 恢复会话，自动避开本机已有会话")
        self.session_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.session_list.customContextMenuRequested.connect(
            lambda pos: self.session_menu.exec(self.session_list.mapToGlobal(pos))
        )
        self.more_session_btn = QPushButton("更多")
        self.more_session_btn.setObjectName("Ghost")
        self.more_session_btn.setMenu(self.session_menu)
        self.more_session_btn.setToolTip("重命名、删除、导出、备份与导入对话")
        lv.addWidget(new_btn)
        lv.addWidget(self.session_list, stretch=1)
        lv.addWidget(self.more_session_btn)
        self.left_panel = left
        self._chat_splitter = splitter
        splitter.addWidget(left)

        # 中栏：顶部本轮约束横幅 + 消息区 + 可滚动选项区 + 输入框
        mid = QWidget()
        mv = QVBoxLayout(mid)
        mv.setContentsMargins(6, 0, 6, 0)
        mv.setSpacing(6)

        # P0-1：本轮要求（字数 / 格式 / 主题 / 联网 / 历史 / 长期记忆）常驻显示在对话区顶部。
        self.scope_banner = QFrame()
        self.scope_banner.setObjectName("ScopeBanner")
        from perchlm.ui.theme import T as _KT_TOKENS

        self.scope_banner.setStyleSheet(
            f"QFrame#ScopeBanner {{ background-color: {_KT_TOKENS.accent_soft}; "
            f"border: 1px solid {_KT_TOKENS.accent}; border-radius: 8px; padding: 6px; }}"
        )
        sb = QHBoxLayout(self.scope_banner)
        sb.setContentsMargins(10, 6, 10, 6)
        sb.setSpacing(8)
        self.scope_banner_lbl = QLabel("本轮约束：尚未发送；新消息会重新解析主题 / 字数 / 格式 / 联网方式。")
        self.scope_banner_lbl.setWordWrap(True)
        self.scope_banner_lbl.setStyleSheet(
            f"background: transparent; border: none; color: {_KT_TOKENS.text}; font-size: 11.5px;"
        )
        sb.addWidget(self.scope_banner_lbl, stretch=1)
        self.scope_memory_btn = QPushButton("查看记忆")
        self.scope_memory_btn.setToolTip("查看 / 新增 / 删除长期记忆（只有明确说“记住”才会写入）")
        self.scope_memory_btn.clicked.connect(self._open_long_term_memory_dialog)
        self.scope_clear_btn = QPushButton("清除本轮约束")
        self.scope_clear_btn.setToolTip(
            "清除界面里这一轮的约束快照（主题 / 字数 / 格式 / 联网）；下一条消息会按新输入重新判断。"
        )
        self.scope_clear_btn.clicked.connect(self._on_clear_turn_scope)
        sb.addWidget(self.scope_memory_btn)
        sb.addWidget(self.scope_clear_btn)
        mv.addWidget(self.scope_banner)

        self.chat_display = QTextBrowser()
        self.chat_display.setReadOnly(True)
        self.chat_display.setOpenLinks(False)  # 自己处理来源气泡与外部链接点击
        self.chat_display.setOpenExternalLinks(False)
        self.chat_display.anchorClicked.connect(self._on_chat_anchor_clicked)
        self.chat_display.setMinimumHeight(110)
        # 消息区直接坐在 Kit 背景上（参考图没有额外描边卡片）
        self.chat_display.setStyleSheet(
            "background: transparent; border: none; padding: 2px;"
        )
        self.chat_display.verticalScrollBar().valueChanged.connect(
            self._on_chat_scrollbar_value_changed
        )

        # Kit 空状态：居中标题 + 2×2 示例卡（点击只把提示词填进输入卡片，不自动发送）
        from perchlm.ui.components import ExampleCard as KitExampleCard

        self.empty_view = QWidget()
        ev = QVBoxLayout(self.empty_view)
        ev.setContentsMargins(24, 24, 24, 24)
        ev.setSpacing(14)
        ev.addStretch(1)
        # 空状态品牌标记：随主题的透明版图标（深色底四角无白边）
        from perchlm.core.config import resource_root

        hero_logo = QLabel()
        logo_file = resource_root() / "assets" / "perchlm-icon-transparent.png"
        if logo_file.is_file():
            hero_logo.setPixmap(
                QPixmap(str(logo_file)).scaled(44, 44, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
            )
            hero_logo.setAlignment(Qt.AlignmentFlag.AlignHCenter)
            ev.addWidget(hero_logo)
        hero = QLabel("有什么可以帮你？")
        hero.setObjectName("PageTitle")
        hero.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        ev.addWidget(hero)
        hero_hint = QLabel("全部在本机运行，不联网也可以")
        hero_hint.setObjectName("Muted")
        hero_hint.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        ev.addWidget(hero_hint)
        self.example_cards = []
        example_grid = QGridLayout()
        example_grid.setSpacing(10)
        for i, (card_title, card_desc, card_prompt) in enumerate(
            self._EXAMPLE_PROMPTS
        ):
            example_card = KitExampleCard(card_title, card_desc, card_prompt)
            example_card.clicked.connect(self._on_example_prompt)
            example_grid.addWidget(example_card, i // 2, i % 2)
            self.example_cards.append(example_card)
        ev.addLayout(example_grid)
        ev.addStretch(1)
        mv.addWidget(self.empty_view, stretch=1)
        mv.addWidget(self.chat_display, stretch=1)

        # Kit 结果区：StepBar（本轮过程）/ FileResultCard（生成文件）/ FailureCard（失败重试）
        # 信号统一转成既有锚点 URL，复用 _on_chat_anchor_clicked，不复制业务逻辑。
        from perchlm.ui.components import StepBar as KitStepBar

        self.kit_result_strip = QWidget()
        rstrip = QVBoxLayout(self.kit_result_strip)
        rstrip.setContentsMargins(0, 0, 0, 0)
        rstrip.setSpacing(8)
        self.kit_steps = KitStepBar()
        self.kit_steps.hide()
        rstrip.addWidget(self.kit_steps)
        self.kit_file_slot = QVBoxLayout()
        self.kit_file_slot.setContentsMargins(0, 0, 0, 0)
        self.kit_file_slot.setSpacing(8)
        rstrip.addLayout(self.kit_file_slot)
        self.kit_failure_slot = QVBoxLayout()
        self.kit_failure_slot.setContentsMargins(0, 0, 0, 0)
        self.kit_failure_slot.setSpacing(8)
        rstrip.addLayout(self.kit_failure_slot)
        self._kit_cards: list = []
        self.kit_result_strip.hide()
        mv.addWidget(self.kit_result_strip)

        # 选项控制区：高度按内容申请；窗口矮时只滚动这一块，消息区和输入框始终可见。
        options = QWidget()
        ov = QVBoxLayout(options)
        ov.setContentsMargins(0, 0, 0, 0)
        ov.setSpacing(4)

        self.mode_cb = QComboBox()
        self.mode_cb.addItem("日常问答", "daily")
        self.mode_cb.addItem("联网查资料", "online")
        self.mode_cb.addItem("生成文件", "files")
        self.mode_cb.addItem("自定义", "custom")
        self.mode_cb.setToolTip("日常问答：普通聊天；联网查资料：先搜索再回答；生成文件：自动生成 Word/PPT/文件；单项设置改动后显示“自定义”")
        self.mode_cb.currentIndexChanged.connect(self._on_mode_changed)
        self.mode_cb.setVisible(False)

        # 模式 chip：点击弹出菜单，底层仍由 mode_cb 驱动（保持原有联动逻辑）
        self.mode_chip = components.chip("日常问答", icon_name="spark")
        self.mode_chip.setToolTip("模式：日常问答 / 联网查资料 / 生成文件；手改下方开关会显示“自定义”")
        self.mode_menu = QMenu(self.mode_chip)
        self.mode_menu.aboutToShow.connect(self._rebuild_mode_menu)
        self.mode_chip.setMenu(self.mode_menu)
        self.mode_cb.currentIndexChanged.connect(self._sync_mode_chip)

        chip_row = QHBoxLayout()
        chip_row.setSpacing(8)
        chip_row.addWidget(self.mode_chip)
        ov.addLayout(chip_row)

        self.upload_btn = QPushButton("上传文件")
        self.upload_btn.setObjectName("Chip")
        self.upload_menu = QMenu(self)
        self.upload_menu.setToolTipsVisible(True)
        self.upload_menu.aboutToShow.connect(self._refresh_upload_menu)
        self.upload_btn.setMenu(self.upload_menu)
        self.upload_btn.setToolTip("文本/代码和 PDF 任何文本模型可用；图片仅在视觉模型并配置 mmproj 时可用")
        self.img_status_lbl = QLabel("未附加文件")
        self.img_status_lbl.setObjectName("Faint")
        clear_ctx_btn = QPushButton("清空上下文")
        clear_ctx_btn.setObjectName("Ghost")
        clear_ctx_btn.clicked.connect(self._on_clear_context)
        self.clear_ctx_btn = clear_ctx_btn

        opt_row = QHBoxLayout()
        self.web_search_cb = QCheckBox("联网搜索")
        self.web_search_cb.setToolTip("联网模式默认检索；纯问候、代码、翻译、数学、写作、本机时间等本地豁免项除外；关闭则完全不搜索")
        self.kb_cb = QCheckBox("本地知识库")
        self.kb_cb.setEnabled(self.extension_center is not None)
        self.kb_cb.setToolTip("回答前检索本地知识库（BM25），把命中的资料作为资料来源附带到问题里；不会上传任何文档")
        self.web_opt_btn = QPushButton("联网判断优化")
        self.web_opt_btn.setToolTip("查看模型分档阈值、本机示例库与统计，并运行 14 条离线评测自检")
        self.web_opt_btn.clicked.connect(self.open_optimization_dialog)
        self.memory_btn = QPushButton("长期记忆")
        self.memory_btn.setToolTip(
            "查看/删除长期记忆。只有用户明确说“记住 / 长期记住 / 以后都按这个”才会写入；"
            "普通对话不会自动进入长期记忆，也不会跨主题继承旧要求。"
        )
        self.memory_btn.clicked.connect(self._open_long_term_memory_dialog)
        self.deep_think_cb = QCheckBox("深度思考")
        self.deep_think_cb.setChecked(True)
        self.deep_think_cb.setToolTip(
            "开启后普通模型会先单独思考再回答（更慢）；DeepSeek-R1/QwQ/Qwen3 等推理模型会直接显示原生思考内容。"
        )
        opt_row.addWidget(self.web_search_cb)
        opt_row.addWidget(self.kb_cb)
        opt_row.addWidget(self.web_opt_btn)
        opt_row.addWidget(self.memory_btn)
        opt_row.addWidget(self.deep_think_cb)
        opt_row.addStretch()
        self._advanced_opt_widget = QWidget()
        self._advanced_opt_widget.setLayout(opt_row)
        opt_row.setContentsMargins(0, 0, 0, 0)
        ov.addWidget(self._advanced_opt_widget)

        self.web_status_lbl = QLabel("")
        self.web_status_lbl.setWordWrap(True)
        self.web_status_lbl.setObjectName("Faint")
        ov.addWidget(self.web_status_lbl)

        # 输入区上方的快速模型切换条
        self.model_cb = QComboBox()
        self.model_cb.setMinimumContentsLength(10)
        self.model_cb.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.model_cb.setPlaceholderText("选择已下载的本地模型...")
        self.model_cb.setToolTip("选择模型会自动停止当前推理服务并启动所选模型")
        self.model_cb.currentIndexChanged.connect(self._on_model_selected)
        self.model_cb.setVisible(False)
        self.model_refresh_btn = QPushButton("刷新模型")
        self.model_refresh_btn.setObjectName("Ghost")
        self.model_refresh_btn.clicked.connect(self.refresh_model_list)
        self.model_status_lbl = QLabel("")
        self.model_status_lbl.setObjectName("Faint")
        # 模型 chip：点击弹出模型菜单，选择后仍走 model_cb 的原有切换逻辑
        self.model_chip = components.chip("选择模型", icon_name="box")
        self.model_chip.setToolTip("选择模型会自动停止当前推理服务并启动所选模型")
        self.model_menu = QMenu(self.model_chip)
        self.model_menu.aboutToShow.connect(self._rebuild_model_menu)
        self.model_chip.setMenu(self.model_menu)
        self.model_cb.currentIndexChanged.connect(self._sync_model_chip)
        chip_row.addWidget(self.model_chip)
        chip_row.addWidget(self.upload_btn)
        chip_row.addWidget(self.img_status_lbl, 1)
        chip_row.addWidget(self.model_refresh_btn)
        chip_row.addWidget(self.clear_ctx_btn)
        ov.addWidget(self.model_status_lbl)

        metrics_row = QHBoxLayout()
        self.infer_metrics_lbl = QLabel("本轮推理：—")
        self.infer_metrics_lbl.setWordWrap(True)
        from perchlm.ui.theme import T as _KT_METRIC

        self.infer_metrics_lbl.setStyleSheet(f"color: {_KT_METRIC.accent}; font-size: 11.5px;")
        self.infer_metrics_lbl.setToolTip(
            "缓存命中 = 复用的提示词 token / 总提示词 token；"
            "生成速度来自 llama-server 的 timings.predicted_per_second，不是字符估算。"
        )
        metrics_row.addWidget(self.infer_metrics_lbl)
        metrics_row.addStretch()
        ov.addLayout(metrics_row)

        # 直接在当前对话里使用的双模型协作开关 + 子模型/角色。
        collab_row = QHBoxLayout()
        self.collab_cb = QCheckBox("双模型协作")
        self.collab_cb.setToolTip(
            "勾选后发送：主模型会调用子模型，主模型与子模型的交流过程直接显示在下面这条对话里。"
            "子模型自动启动（CPU），任务结束自动关闭。"
        )
        self.collab_cb.toggled.connect(self._on_collab_toggled)
        self.collab_model_cb = QComboBox()
        self.collab_model_cb.setMinimumContentsLength(10)
        self.collab_model_cb.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.collab_model_cb.setEnabled(False)
        self.collab_model_cb.setToolTip("选择另一个本地 GGUF 文本模型作为子模型；和主模型不能相同")
        self.collab_role_cb = QComboBox()
        self.collab_role_cb.setEnabled(False)
        for key, preset in SIMPLE_ROLE_PRESETS.items():
            self.collab_role_cb.addItem(str(preset["label"]), key)
        assistant_idx = self.collab_role_cb.findData("assistant")
        if assistant_idx >= 0:
            self.collab_role_cb.setCurrentIndex(assistant_idx)
        self.collab_hint = QLabel("勾选后发送；子模型自动启动，两个模型的交流都显示在对话里")
        self.collab_hint.setObjectName("Faint")
        collab_row.addWidget(self.collab_cb)
        collab_row.addWidget(QLabel("子模型："))
        collab_row.addWidget(self.collab_model_cb, stretch=1)
        collab_row.addWidget(QLabel("角色："))
        collab_row.addWidget(self.collab_role_cb)
        self._advanced_collab_widget = QWidget()
        self._advanced_collab_widget.setLayout(collab_row)
        collab_row.setContentsMargins(0, 0, 0, 0)
        ov.addWidget(self._advanced_collab_widget)
        self.collab_hint.setWordWrap(True)
        ov.addWidget(self.collab_hint)

        file_row = QHBoxLayout()
        file_row.addWidget(QLabel("文件输出："))
        self.auto_file_cb = QComboBox()
        self.auto_file_cb.addItem("自动识别（说 Word / PPT 就生成）", "auto")
        self.auto_file_cb.addItem("只显示文字（不自动生成文件）", "")
        self.auto_file_cb.addItem("回答后自动生成 Word 报告 (.docx)", "docx")
        self.auto_file_cb.addItem("回答后自动生成 PPT 演示 (.pptx)", "pptx")
        self.auto_file_cb.setToolTip(
            "默认自动识别：输入里说“做一个 Word/报告/总结/PPT/幻灯片”就自动生成对应文件。"
            "也可以手动指定 Word/PPT，或选“只显示文字”。回答完成后可在弹窗里直接打开文件。"
        )
        file_row.addWidget(self.auto_file_cb)
        file_row.addSpacing(10)
        file_row.addWidget(QLabel("执行方式："))
        self.execution_mode_cb = QComboBox()
        self.execution_mode_cb.addItem("自动（推荐）", "auto")
        self.execution_mode_cb.addItem("自由工具循环", "free")
        self.execution_mode_cb.addItem("分步项目执行", "guided")
        self.execution_mode_cb.setToolTip(
            "自动：小模型的多文件项目任务使用分步引导，其他任务保留自由工具循环；"
            "自由：所有任务由主模型自主调用工具；分步：程序逐文件验收，适合小模型项目任务。"
        )
        configured_mode = str(getattr(self.config, "agent_execution_mode", "auto") or "auto")
        mode_index = self.execution_mode_cb.findData(configured_mode)
        self.execution_mode_cb.setCurrentIndex(max(0, mode_index))
        self.execution_mode_cb.currentIndexChanged.connect(self._on_execution_mode_changed)
        file_row.addWidget(self.execution_mode_cb)
        self.auto_file_hint = QLabel("自动保存到 ~/.perchlm/exports；说 Word/PPT/报告就自动生成")
        self.auto_file_hint.setObjectName("Faint")
        self.auto_file_hint.setWordWrap(True)
        self._advanced_file_widget = QWidget()
        self._advanced_file_widget.setLayout(file_row)
        file_row.setContentsMargins(0, 0, 0, 0)
        ov.addWidget(self._advanced_file_widget)
        ov.addWidget(self.auto_file_hint)

        project_row = QHBoxLayout()
        self.project_cb = QCheckBox("本地项目模式（实验）")
        self.project_cb.setToolTip(
            "让本地模型真正操作一个项目文件夹：读文件、写代码、运行 Python 测试、生成 PPT/Word。"
            "模型只被允许访问这个工作区；项目模式有文件写入和代码执行风险，请只在可信/已备份的文件夹使用。"
        )
        self.project_dir_in = QLineEdit(str(DEFAULT_APP_HOME / "projects" / "local_workspace"))
        self.project_dir_in.setPlaceholderText("工作区文件夹（模型只能读写这里）")
        self.project_browse_btn = QPushButton("选择工作区")
        self.project_browse_btn.clicked.connect(self._on_project_workspace_browse)
        self.project_open_btn = QPushButton("打开工作区")
        self.project_open_btn.clicked.connect(self._on_project_workspace_open)
        project_row.addWidget(self.project_cb)
        project_row.addWidget(QLabel("工作区："))
        project_row.addWidget(self.project_dir_in, stretch=1)
        project_row.addWidget(self.project_browse_btn)
        project_row.addWidget(self.project_open_btn)
        self.project_hint = QLabel("勾选后发送会使用本地工具智能体：可读写工作区、运行 .py、生成 .pptx/.docx；可与上方“双模型协作”同时开启")
        self.project_hint.setObjectName("WarnText")
        self.project_hint.setWordWrap(True)
        self._advanced_project_widget = QWidget()
        self._advanced_project_widget.setLayout(project_row)
        project_row.setContentsMargins(0, 0, 0, 0)
        ov.addWidget(self._advanced_project_widget)
        ov.addWidget(self.project_hint)

        self._options_scroll = SizedScrollArea.create(options, min_height=44)

        # 输入卡片：Kit Composer（模式/模型 chip、上传、发送）
        from perchlm.ui.components import Composer as KitComposer

        self.kit_composer = KitComposer(
            modes=("日常问答", "联网查资料", "生成文件"),
            models=("选择模型",),
        )
        self.kit_composer.send_requested.connect(self._on_kit_send)
        self.kit_composer.attach_requested.connect(self._on_kit_attach)
        self.kit_composer.mode_changed.connect(self._on_kit_mode)
        self.kit_composer.model_changed.connect(self._on_kit_model)
        mv.addWidget(self.kit_composer)

        # 旧控件保留为状态持有者（隐藏），逻辑与后端不改；视觉由 Kit Composer 承担
        composer = QWidget()
        cv = QVBoxLayout(composer)
        cv.setContentsMargins(0, 0, 0, 0)
        cv.setSpacing(8)
        cv.addWidget(self._options_scroll)

        in_row = QHBoxLayout()
        self.prompt_input = QPlainTextEdit()
        self.prompt_input.setMaximumHeight(78)
        self.prompt_input.setPlaceholderText("输入你的问题：回车发送，Shift+回车换行...")
        self.prompt_input.installEventFilter(self)
        self.send_btn = QPushButton("发送")
        self.send_btn.setObjectName("SendBtn")
        self.send_btn.setToolTip("发送（回车）")
        self.send_btn.setFixedSize(84, 36)
        self.send_btn.clicked.connect(self._on_send)
        self.stop_btn = QPushButton("停止生成")
        self.stop_btn.setObjectName("Ghost")
        self.stop_btn.setFixedSize(84, 36)
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self._on_stop)

        btn_col = QVBoxLayout()
        btn_col.addWidget(self.send_btn)
        btn_col.addWidget(self.stop_btn)
        in_row.addWidget(self.prompt_input, stretch=1)
        in_row.addLayout(btn_col)
        cv.addLayout(in_row)
        composer.setVisible(False)
        mv.addWidget(composer)
        splitter.addWidget(mid)

        # 右栏：场景提示词 + 参数面板
        right = QFrame()
        right.setObjectName("Panel")
        self.right_panel = right
        rv = QVBoxLayout(right)
        rv.addWidget(QLabel("场景提示词模板："))
        self.tpl_cb = QComboBox()
        all_tpls = {**BUILTIN_PROMPT_TEMPLATES, **self.config.custom_prompt_templates}
        self.tpl_cb.addItems(list(all_tpls.keys()))
        self.tpl_cb.currentTextChanged.connect(self._apply_template)
        rv.addWidget(self.tpl_cb)

        self.sys_prompt_edit = QPlainTextEdit()
        self.sys_prompt_edit.setMaximumHeight(90)
        self.sys_prompt_edit.setPlainText(BUILTIN_PROMPT_TEMPLATES["通用助手"])
        rv.addWidget(self.sys_prompt_edit)

        form = QFormLayout()
        self.temp_sb = QDoubleSpinBox()
        self.temp_sb.setRange(0.0, 2.0)
        self.temp_sb.setSingleStep(0.1)
        self.temp_sb.setValue(0.7)
        self.temp_sb.setToolTip("温度：越高回答越发散、越有创意；越低越稳定保守。")

        self.top_p_sb = QDoubleSpinBox()
        self.top_p_sb.setRange(0.05, 1.0)
        self.top_p_sb.setSingleStep(0.05)
        self.top_p_sb.setValue(0.9)
        self.top_p_sb.setToolTip("Top-P：控制候选词范围；通常保持 0.9，越低越保守。")

        self.top_k_sb = QSpinBox()
        self.top_k_sb.setRange(1, 200)
        self.top_k_sb.setValue(40)
        self.top_k_sb.setToolTip("Top-K：每步只从概率最高的 K 个词里选；越大越发散。")

        self.max_tok_sb = QSpinBox()
        self.max_tok_sb.setRange(64, 32768)
        self.max_tok_sb.setSingleStep(256)
        self.max_tok_sb.setValue(2048)
        self.max_tok_sb.setToolTip("最大长度：单次回答最多生成多少 token。")

        self.rep_sb = QDoubleSpinBox()
        self.rep_sb.setRange(1.0, 2.0)
        self.rep_sb.setSingleStep(0.05)
        self.rep_sb.setValue(1.1)
        self.rep_sb.setToolTip("重复惩罚：高于 1 会减少重复用词。")

        form.addRow("温度 (Temp):", self.temp_sb)
        form.addRow("Top-P:", self.top_p_sb)
        form.addRow("Top-K:", self.top_k_sb)
        form.addRow("最大长度:", self.max_tok_sb)
        form.addRow("重复惩罚:", self.rep_sb)
        rv.addLayout(form)
        rv.addStretch()
        # 旧采样/模板面板只作为「状态持有者」保留（抽屉双向同步要读它的值），
        # 视觉上永久隐藏，绝不与 Kit 抽屉同时出现；隐藏控件在 splitter 里占 0 宽。
        right.hide()
        splitter.addWidget(right)

        # Kit 高级抽屉：与旧参数控件双向同步，视觉由 Kit 决定
        from perchlm.ui.components import InspectorDrawer

        self.kit_drawer = InspectorDrawer()
        self.kit_drawer.param_changed.connect(self._on_kit_param)
        self.kit_drawer.hide()
        splitter.addWidget(self.kit_drawer)

        splitter.setChildrenCollapsible(False)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setStretchFactor(2, 0)
        splitter.setStretchFactor(3, 0)
        splitter.setSizes([224, 620, 0, 0])
        # 窄窗口（1280）下：会话栏 224 + 抽屉 312 必须放得下，中栏留最小可读宽度
        mid.setMinimumWidth(360)
        # 默认简洁模式：常用模式由下拉选择，所有细项归档到高级模式。
        for _cb in (self.web_search_cb, self.kb_cb, self.deep_think_cb, self.project_cb, self.collab_cb):
            _cb.toggled.connect(lambda _checked: self._sync_mode_from_options())
        self.auto_file_cb.currentIndexChanged.connect(lambda _idx: self._sync_mode_from_options())
        return splitter

    def _build_arena_view(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)

        # Kit 双模型骨架：标题行（左标题 + 右侧导出）+ 参数行 + 两列结果卡 + 输入卡
        head_row = QHBoxLayout()
        arena_title = QLabel("同一问题，两个模型并排回答")
        arena_title.setObjectName("CardTitle")
        head_row.addWidget(arena_title, 1)
        self.arena_export_btn = components.button("导出对比", kind="ghost", icon_name="download")
        self.arena_export_btn.setToolTip("把同一问题的两侧回答导出成 Markdown 对比文件")
        self.arena_export_btn.clicked.connect(self._export_arena_comparison)
        head_row.addWidget(self.arena_export_btn)
        v.addLayout(head_row)

        top = QHBoxLayout()
        self.arena_left_model_lbl = QLabel("左侧模型：请先在本地模型库启动一个模型")
        self.arena_left_model_lbl.setObjectName("AccentText")
        top.addWidget(self.arena_left_model_lbl)
        top.addWidget(QLabel("右侧模型："))
        self.arena_right_model_cb = QComboBox()
        self.arena_right_model_cb.setMinimumContentsLength(10)
        self.arena_right_model_cb.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.arena_right_model_cb.setToolTip(
            "选一个本地 GGUF 文本模型，点对比时自动在本机空闲端口启动（CPU）；"
            "选‘不使用自动第二模型’才会使用下面的手动接口。"
        )
        top.addWidget(self.arena_right_model_cb, stretch=1)
        self.arena_web_search_cb = QCheckBox("联网搜索")
        self.arena_web_search_cb.setChecked(True)
        self.arena_web_search_cb.setToolTip(
            "沿用单对话的检索判别：默认搜；纯问候/代码/翻译/数学/写作等本地豁免才跳过。"
            "搜索一次，把同一份来源上下文交给左右两个模型。"
        )
        top.addWidget(self.arena_web_search_cb)
        self.arena_manual_btn = QPushButton("高级：手动接口")
        self.arena_manual_btn.setCheckable(True)
        self.arena_manual_btn.toggled.connect(self._on_arena_manual_toggled)
        top.addWidget(self.arena_manual_btn)
        v.addLayout(top)

        self.arena_manual_panel = QWidget()
        manual = QHBoxLayout(self.arena_manual_panel)
        manual.setContentsMargins(0, 0, 0, 0)
        self.left_url_in = QLineEdit("http://127.0.0.1:11435/v1")
        self.right_url_in = QLineEdit("http://127.0.0.1:11436/v1")
        check_cap_btn = QPushButton("硬件双载预检")
        check_cap_btn.clicked.connect(self._on_check_dual_capacity)
        manual.addWidget(QLabel("左侧接口:"))
        manual.addWidget(self.left_url_in)
        manual.addWidget(QLabel("右侧接口:"))
        manual.addWidget(self.right_url_in)
        manual.addWidget(check_cap_btn)
        self.arena_manual_panel.setVisible(False)
        v.addWidget(self.arena_manual_panel)

        self.arena_status_lbl = QLabel("右侧子模型会自动在本机启动；任务结束后自动关闭。")
        self.arena_status_lbl.setWordWrap(True)
        self.arena_status_lbl.setObjectName("Faint")
        v.addWidget(self.arena_status_lbl)

        panes = QHBoxLayout()
        panes.setSpacing(12)
        left_box = QVBoxLayout()
        left_hdr = QHBoxLayout()
        left_hdr.addWidget(components.Badge("模型 A", "accent"))
        self.arena_left_title_lbl = QLabel("左侧模型")
        self.arena_left_title_lbl.setObjectName("CardTitle")
        left_hdr.addWidget(self.arena_left_title_lbl)
        self.arena_left_meta_lbl = QLabel("实时输出")
        self.arena_left_meta_lbl.setObjectName("Muted")
        left_hdr.addWidget(self.arena_left_meta_lbl, 1)
        self.stop_left_btn = QPushButton("停止左侧")
        self.stop_left_btn.setObjectName("Ghost")
        self.stop_left_btn.clicked.connect(lambda: self._arena_left_worker and self._arena_left_worker.request_stop())
        left_hdr.addWidget(self.stop_left_btn)
        self.left_out = QTextEdit()
        self.left_out.setReadOnly(True)
        left_card = QFrame()
        left_card.setObjectName("Card")
        left_card_layout = QVBoxLayout(left_card)
        left_card_layout.setContentsMargins(14, 12, 14, 12)
        left_card_layout.setSpacing(8)
        left_card_layout.addLayout(left_hdr)
        left_card_layout.addWidget(self.left_out, 1)

        right_box = QVBoxLayout()
        right_hdr = QHBoxLayout()
        right_hdr.addWidget(components.Badge("模型 B", "neutral"))
        self.arena_right_title_lbl = QLabel("右侧模型")
        self.arena_right_title_lbl.setObjectName("CardTitle")
        right_hdr.addWidget(self.arena_right_title_lbl)
        self.arena_right_meta_lbl = QLabel("实时输出")
        self.arena_right_meta_lbl.setObjectName("Muted")
        right_hdr.addWidget(self.arena_right_meta_lbl, 1)
        self.stop_right_btn = QPushButton("停止右侧")
        self.stop_right_btn.setObjectName("Ghost")
        self.stop_right_btn.clicked.connect(lambda: self._arena_right_worker and self._arena_right_worker.request_stop())
        right_hdr.addWidget(self.stop_right_btn)
        self.right_out = QTextEdit()
        self.right_out.setReadOnly(True)
        right_card = QFrame()
        right_card.setObjectName("Card")
        right_card_layout = QVBoxLayout(right_card)
        right_card_layout.setContentsMargins(14, 12, 14, 12)
        right_card_layout.setSpacing(8)
        right_card_layout.addLayout(right_hdr)
        right_card_layout.addWidget(self.right_out, 1)

        panes.addWidget(left_card, 1)
        panes.addWidget(right_card, 1)
        v.addLayout(panes, stretch=1)

        composer = QFrame()
        composer.setObjectName("Raised")
        composer_layout = QVBoxLayout(composer)
        composer_layout.setContentsMargins(14, 12, 14, 12)
        in_row = QHBoxLayout()
        self.arena_input = QLineEdit()
        self.arena_input.setPlaceholderText("输入同一个问题，同时发给左右两个本地模型并排流式对比...")
        self.arena_input.returnPressed.connect(self._on_send_arena)
        send_both = QPushButton("双向并发对比")
        send_both.setObjectName("Primary")
        send_both.clicked.connect(self._on_send_arena)
        in_row.addWidget(self.arena_input, stretch=1)
        in_row.addWidget(send_both)
        composer_layout.addLayout(in_row)
        v.addWidget(composer)
        # 双模型页在 QStackedWidget 里时同样参与最小宽度计算：允许它被压缩（窄窗口不撑出横向滚动条）
        for _wide in (
            w, self.arena_left_model_lbl, self.arena_right_model_cb, self.arena_web_search_cb,
            self.arena_manual_btn, self.left_url_in, self.right_url_in, self.arena_input,
        ):
            try:
                _wide.setMinimumWidth(0)
            except Exception:
                pass
        self.arena_right_model_cb.setMinimumContentsLength(6)
        # 水平方向允许被压缩（Ignored 让 QStackedWidget 的最小宽度不再被这一页顶到 1100+）
        w.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        return w
