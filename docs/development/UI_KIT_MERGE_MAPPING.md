# UI Kit 合并 · 功能映射表

> 状态：**已完成**。Kit 的 `theme.py` / `components.py` 按“原样复制”落库且未改数值；主窗口外壳与 8 个页面全部走 Kit token 与 Kit 组件；`perchlm/ui/legacy/` 已删除，全站单一主题。逐页结论与剩余差异见 `UI_KIT_MERGE_REPORT.md`。

## 0. 基线

| 项目 | 内容 |
|---|---|
| 合并前 tag | `uikit-merge-baseline-v4.2.0` |
| 用户数据 | `PerchLM_UI改版2_基线_20261222/user_data_backup/`（只复制） |
| 测试基线 | 292 项通过（合并后当前仍为 292 项通过） |

## 1. Kit 落库清单

| Kit 文件 | 落库位置 | 处理 |
|---|---|---|
| `perchlm_ui/theme.py` | `perchlm/ui/theme.py` | **原样复制**（token `T` + `qss()`），未改数值 |
| `perchlm_ui/components.py` | `perchlm/ui/components.py` | **原样复制**，未改尺寸/字重/间距 |
| `assets/perchlm-transparent.ico` | `PerchLM.ico`、`assets/PerchLM.ico` | 替换（无白角），PyInstaller 图标随之更新 |
| `assets/perchlm-icon-transparent.png` | `assets/perchlm-icon-transparent.png` | 导航品牌区 34px 使用 |
| `pages.py` / `main_window.py` | 仅作骨架参考 | 逐页替换现有布局 |
| `screenshots/*.png` | 对照参考 | 交付时同场景对照 |

过渡层 `perchlm/ui/legacy/{theme_legacy,components_legacy}.py` 已在合并收尾时**整目录删除**；页面里原来的轻量入口（`label/Card/Badge/button/chip/PageHeader/EmptyState`）改由 `perchlm/ui/kit_ui.py` 落到 Kit token 上，Kit 本体未改一行。

## 2. 全局外壳

| 现有 | Kit 位置 | 状态 |
|---|---|---|
| QListWidget 导航（196px） | `NavItem` 按钮列（232px，`QFrame#Nav`） | 已替换 |
| 品牌区 | 透明 `perchlm-icon-transparent.png` + `CardTitle`/`Faint` 两行 | 已替换 |
| 高级模式开关 | 导航底部 `QCheckBox`，仍持久化 `AppConfig.advanced_mode` | 已接 |
| 版本号 | `label(f"v{APP_VERSION} · 本地离线运行","Faint")` | 已接 |
| 顶部硬件概览条 | `ChatPage` 页眉 `HardwarePill`（点击重新检测） | 已替换（主窗口旧硬件卡保留为对象但隐藏） |
| 全局 QSS | `qss()` 单一样式表 | 已替换（旧 QSS 已停用） |

## 3. 逐页映射

### 3.1 对话页

| 现有控件/功能 | Kit 组件 | 接线 |
|---|---|---|
| 会话列表、新建、更多菜单（重命名/删除/导出 MD/TXT/备份/导入） | `_sessions()` 面板 + 菜单 | 保留现有 `_create_new_session/_on_rename_session/_on_delete_session/_export_session/_import_sessions_backup`；删除保留二次确认 |
| 单模型/并排切换 | `SegmentedControl` + `ChatPage.set_state("empty/chat/dual")` | `changed` → 现有 `_switch_mode` |
| 消息渲染（用户/助手、步骤条、文件卡、失败卡、来源） | `StepBar`、`FileResultCard`、`FailureCard` | 已接：正文仍是 `QTextBrowser`（流式契约），Kit 三件套接在消息区下方结果栏，只对最后一条助手消息生效，信号转成 `openfile:/openfolder:/retry_simple:/retry_same:/details:` 锚点由 `_on_chat_anchor_clicked` 处理 |
| 输入框、模式、模型、上传、发送、停止 | `Composer`（send_requested/attach_requested/mode_changed/model_changed） | 分别接 `_on_send`、现有上传菜单、`_apply_chat_mode`/`_sync_mode_from_options`、`model_cb` 切换、`_on_stop` |
| 高级抽屉（温度/top_p/top_k/max_tokens/重复惩罚/系统提示词/接口/双模型/文件输出/执行方式/项目模式/工作区） | `InspectorDrawer.param_changed` | 逐项映射到现有控件与 `config`；显隐持久化 `advanced_mode` |
| 硬件一句话、点击重新检测 | `HardwarePill` | 文案来自 `current_card`；点击打开硬件详情/重新检测 |
| 本轮约束横幅、判断有误反馈、离线评测、文件生成弹窗 | 保留现有对话框/横幅 | Kit 无对应组件，按现有 token 补样式 |

### 3.2 模型市场

| 现有 | Kit | 接线 |
|---|---|---|
| 搜索、来源/格式/参数/任务筛选、排序、快速芯片 | `QLineEdit` + `ChipMenuButton`/`QComboBox` | 保留 `catalog.filter_items` 逻辑 |
| 模型卡（名称/参数/量化/大小/判定/下载） | `ModelCard`（`action`、`set_state`） | `download`→`_start_download`；`use`→`on_set_current_model`；`details`→现有详情；`cancel`→暂停/取消 |
| 下载队列（进度/速度/暂停/取消） | `ModelCard.set_state("downloading", percent)` + 现有队列卡 | 现有 `download_mgr` 进度回填 |
| 自定义源、联网搜索、刷新缓存 | `btn()` 次级按钮 | 保留原回调 |
| 空状态 / 网络失败 | Kit 空状态 + 人话错误 | 保留重试 |

### 3.3 本地模型库

| 现有 | Kit | 接线 |
|---|---|---|
| 概览（数量/占用/路径） | `card()` + `label` | 真实索引数据 |
| 列表（收藏/名称/量化/大小/标签/路径/已实测） | 列表行（`card` 行 + `SwitchRow` 风格） | 保留 repo/实测缓存数据；行尾菜单保留补全/导出/删除 |
| 服务启停、后端选择、API 复制、-ngl 手动、日志 | 保留现有控件（Kit 无对应） | 高级模式收纳 |

### 3.4 量化 / 监控 / 扩展 / 设置 / 指南

| 页面 | 现有 → Kit |
|---|---|
| 量化 | 分步表单卡 + 摘要卡（`card()`）；进度条 `QProgressBar`；结果卡用 `FileResultCard`；日志折叠保留 |
| 监控 | 状态卡行（`card()`）+ 曲线（保留 `_MiniLineChart`）；`HardwarePill` 不适用 |
| 扩展 | 插件/子智能体行 → `PluginRow`（`toggled`/`configure`）；MCP/知识库保留现有控件 |
| 设置 | 分组卡（`card()`）+ `SwitchRow`（`toggled`）；保存/恢复默认保留 |
| 指南 | `GuideSteps`（真实步骤状态）+ 文档页签 + FAQ 手风琴 |

## 4. 信号接线清单（逐项）

| Kit 信号 | 接现有回调 | 状态 |
|---|---|---|
| `Composer.send_requested` | `ChatPage._on_kit_send` | 已接 |
| `Composer.attach_requested` | `_on_kit_attach` → 原上传菜单 | 已接 |
| `Composer.mode_changed` | `_on_kit_mode` → `mode_cb`/`_apply_chat_mode` | 已接 |
| `Composer.model_changed` | `_on_kit_model` → `model_cb` → `_on_model_selected` | 已接 |
| `ExampleCard.clicked` | `Composer.set_text`（只填不发） | 已接 |
| `StepBar.set_steps` | 本轮 `parse_collab_content` 真实步骤（done/doing/fail） | 已接 |
| `FileResultCard.open_file/open_folder` | `openfile:/openfolder:` 锚点 → `_on_chat_anchor_clicked` 原逻辑 | 已接 |
| `FailureCard.retry_simple/retry_same/show_details` | `retry_simple:/retry_same:/details:` 锚点 → `_retry_from_message` / 运行详情 | 已接 |
| `ModelCard.action` | 下载/取消/设为当前/详情 | 已接 |
| `PluginRow.toggled/configure` | `center.plugins.enable/disable` + 刷新；选中并滚到工具区 | 已接 |
| `InspectorDrawer.param_changed` | 采样参数/系统提示词/双模型/文件输出/执行方式/项目模式 | 已接 |
| `HardwarePill.clicked` | `PerchLMWindow._refresh_hardware` | 已接 |
| `SegmentedControl.changed` | `_switch_mode` | 已接 |
| `ChatPage.set_advanced` | `AppConfig.advanced_mode` | 已接 |
| `GuideSteps.set_current` | 真实步骤状态 | 已接 |
| `SwitchRow.toggled` | 设置页 5 个开关 → `AppConfig` | 已接 |

## 5. 禁止项自检

- 后端执行/验收/硬件判定/-ngl/下载/推理：**未改**（只改 UI 与接线）。
- 示例数据：Kit 骨架里的示例（会话名、模型名、速度）**禁止进产品**，迁移时全部换真实来源。
- 旧主题叠新主题：`perchlm/ui/legacy/` 已删除，写死 hex 已收口到 Kit token（`grep '#[0-9A-Fa-f]{6}' perchlm/ui` 只剩 Kit 本体与 `kit_ui.py` 的 token 组合）。
- 冻结项：`theme.py` / `components.py` 一行未改；`kit_ui.py` 只是适配层，不含新的视觉数值。
