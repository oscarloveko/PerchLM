# UI Kit 合并报告（完成）

> 结论：**UI Kit 已合并进产品**。`theme.py` / `components.py` 仍为 Kit 原样（未改数值），kit 之外的第二套主题（`perchlm/ui/legacy/`）已删除，8 个页面全部走 Kit token 与 Kit 组件，Kit 组件的信号全部接回原有逻辑。
> 唯一保留的结构性差异：消息正文仍是 `QTextBrowser`（流式渲染与既有测试契约要求 `document()`），因此 Kit 的步骤条/文件卡/失败卡落在消息区**下方结果栏**，而不是像参考图那样嵌在气泡里；详见第 6 节。

## 1. 基线

| 项目 | 内容 |
|---|---|
| 合并前 tag | `uikit-merge-baseline-v4.2.0` |
| 用户数据 | `PerchLM_UI改版2_基线_20261222/user_data_backup/`（只复制，未改动） |
| 提交 | `d48d2f1`→`4c23930`（Kit 落库/导航/页眉/Composer/市场卡/指南步骤）、本轮 `a2acbd0`（删 legacy + 适配层）、`433b2d4`（7 个页面主体）、`9df18cf`（对话空状态 + 结果栏 + 双模型 + 配色收口） |
| 测试 | 292 项通过（`py -3.12 -m unittest discover -s tests`） |
| 逐页功能检查 | `tools/ui_redesign_verification.py` → **32/33 通过**，1 项「未测」＝插件启停（本机 `plugins=0`） |
| 布局冒烟 | `tools/ui_layout_smoke.py` → `errors: []`（1280×720 / 1920×1080 / 2560×1440） |
| 截图 | `r10_final_24/`（8 页 × 3 分辨率，`errors: []`）、`r7_chat_shots/`（空状态/对话/失败/双模型 4 张专项）、`uikit_reference/`（Kit 6 张参考图） |
| 测试稳定性 | 292 项在收尾阶段出现过 1 次单条失败，随后连续 3 次全绿、未能复现（未定位到具体用例），交付前以连续全绿为准 |

## 2. 结构变化

| 变化 | 说明 |
|---|---|
| 新增 `perchlm/ui/kit_ui.py` | Kit 适配层：`label/Card/Badge/button/chip/PageHeader/EmptyState` 落到 Kit token 与 Kit 组件上；旧 kind（`Hint/CardSub/SectionLabel/SoftCard/PrimaryBtn/GhostBtn/ChipBtn`）在这里映射到 Kit 的 `Faint/Muted/SectionTitle/Panel/Primary/Ghost/Chip`。**不新增视觉数值**，Kit 本体未改 |
| 删除 `perchlm/ui/legacy/` | `theme_legacy.py` / `components_legacy.py` 整目录删除，全站单一主题 |
| 退役 `perchlm/ui/pages/extension_tab_builders.py` | 5 个 Tab 已用 Kit 在 `extensions_page.py` 重写，旧 mixin 无引用后删除 |
| `icons_pkg.py` | 默认颜色改取 `T.text2`，不再依赖旧主题 |
| 配色收口 | 消息区 HTML、来源弹窗、评测弹窗、市场下载队列、库页状态文字、监控曲线底色等写死 hex 全部改 Kit token；`grep '#[0-9A-Fa-f]{6}' perchlm/ui` 现在只剩 Kit 本体与 `kit_ui.py` 里的 token 组合 |
| 字体回退链（`main_window.kit_stylesheet()`） | Kit `qss()` 里 `* { font-family: … }` 会让 Windows 上的 Qt 不做逐字形回退，`▾ / ▸ / ▶` 渲染成豆腐块（实测 QLabel/QPushButton 都是）。做法：应用样式表时去掉这条声明，并用 `QFont.setFamilies([ui, "Segoe UI Symbol", "Segoe UI Emoji"])` 设应用字体；Kit 文件未改，只改「怎么用」 |
| Kit `StepBar` 残影 | `set_steps()` 用 `deleteLater()` 换行，旧行在事件循环处理前仍是可见子控件，会叠出新旧两套文字；`_reset_step_bar()` 先把旧行 hide 掉再重建，并对相同步骤签名跳过重建 |

## 3. 逐页状态

| 页面 | 本轮 | 结果 |
|---|---|---|
| 首页 · 模型市场 | 筛选条重排成「搜索 + 筛选胶囊 + 排序胶囊」一条；页眉右侧 `HardwarePill`；`ModelCard` 网格间距 12→16；下载队列卡去硬编码 | 与 `05-market.png` 同构 |
| 本地模型库 | 3 张概览小卡 + 模型列表卡（筛选行 + 表格 + 底部操作行）+ 推理服务卡 + 运行日志卡；修复页眉操作按钮重复 add 的老 bug | Kit 卡片骨架 |
| GGUF 量化 | 3 张概览小卡 + 转换设置卡（4 条表单行）+ 进度与日志卡 | Kit 卡片骨架 |
| 实时资源监控 | 运行状态卡 + 六条曲线各一张 Kit 卡（标题/当前值/峰值用 Kit 文字，折线底色与网格走 token）+ 当前快照卡 | Kit 卡片骨架 |
| 扩展中心 | 插件行改 `PluginRow`（`toggled`→启用/禁用、`configure`→定位到工具区）；5 个页签用 `QFrame#Card` 分组、按钮统一 Kit；0 插件时 Kit `EmptyState` | Kit 骨架 |
| 系统与代理设置 | 8 张分组卡（界面/下载与模型库/网络代理/联网搜索/推理后端/运行时守护/强模型兜底/更新与日志），5 个 `SwitchRow`；字段读写逻辑逐行未改 | 与 `06-settings.png` 同构 |
| 对话页 | 空状态换成 Kit（居中标题 + 2×2 `ExampleCard`）；消息区配色 token 化；新增 Kit 结果栏（`StepBar` / `FileResultCard` / `FailureCard`）；双模型视图加标题行 + `导出对比` + 卡片头显示真实模型名 | 见第 6 节差异 |
| 入门指南 | `GuideSteps` 外包 Kit 卡；FAQ 收进卡；两个 `QTextBrowser` 用 `setDefaultStyleSheet` 改成深色 Kit | 与 Kit 同构 |

## 4. 信号接线（全部已接）

| Kit 信号 | 接到 |
|---|---|
| `Composer.send_requested / attach_requested / mode_changed / model_changed` | `_on_kit_send` / 上传菜单 / `mode_cb` / 真实模型下拉 |
| `SegmentedControl.changed` | `_switch_mode` |
| `InspectorDrawer.param_changed` | 采样参数、系统提示词、双模型、文件输出、执行方式、项目模式（双向写回 `config`） |
| `HardwarePill.clicked` | 硬件详情/重新检测 |
| `ModelCard.action` | 下载 → 下载中（带进度）→ 设为当前；详情；取消 |
| `PluginRow.toggled / configure` | `center.plugins.enable/disable` + 刷新；选中并滚到该插件工具区 |
| `SwitchRow.toggled` | 设置页 5 个开关，直接写回 `AppConfig`（属性仍指向原 `QCheckBox`） |
| `GuideSteps.set_current` | 真实模型数/硬件/会话数/导出文件数 |
| `ExampleCard.clicked` | `Composer.set_text`（只填提示词，不自动发送） |
| `StepBar.set_steps` | 本轮 `parse_collab_content` 的真实步骤（✅ done / ⏳ doing / ⚠ fail） |
| `FileResultCard.open_file / open_folder` | 转成 `openfile:/openfolder:` 锚点 → `_on_chat_anchor_clicked`（复用原有打开逻辑与二次确认） |
| `FailureCard.retry_simple / retry_same / show_details` | 转成 `retry_simple:/retry_same:/details:` 锚点 → `_retry_from_message` / 运行详情展开 |

## 5. Kit 六张参考图逐项结论

| 参考图 | 结论 |
|---|---|
| `01-chat-empty.png` | **对齐**：居中「有什么可以帮你？」+ 副标题 + 2×2 示例卡 + Kit 输入卡片；差异：示例卡文案是 PerchLM 自己的四类任务 |
| `02-chat-conversation.png` | **部分对齐**：消息文字、状态行、步骤（`StepBar`）、文件卡（`FileResultCard` + 真实大小/时间）都已是 Kit；差异：步骤与文件卡在消息区下方结果栏，不在气泡内（见第 6 节） |
| `03-chat-advanced-drawer.png` | **对齐**：Kit `InspectorDrawer`，参数/系统提示词/双模型/文件输出/执行方式/项目模式全接；会话栏选中态仍是桥接样式 |
| `04-chat-dual.png` | **对齐（骨架）**：标题行「同一问题，两个模型并排回答」+ `导出对比`、两张 Kit 卡（徽章 + 真实模型名 + 状态 + 输出）、底部 Kit 输入卡；差异：没有参考图里的 tok/s 元信息（真实速度只在推理结束时有，未强行编造） |
| `05-market.png` | **对齐**：页眉 Pill、一行筛选条、2 列 `ModelCard`；差异：参考图右侧只有 Pill，这里多 3 个 32px 图标按钮（联网搜索/刷新缓存/自定义源，否则功能没入口）；无参考图的下载队列卡按行为保留在下方 |
| `06-settings.png` | **对齐（结构）**：分组卡 + 行内标题/说明 + 右侧开关；差异：功能多，8 张卡（参考 4 张）需滚动；`QCheckBox` 是 16px 方角（Kit `theme.py` 冻结，未改） |

## 6. 已知差异与未做项

1. **消息正文仍是 `QTextBrowser`**：流式 token 追加依赖 `document().find(marker)`（`tests/test_release_hardening.py` 也按这个契约断言），换成控件列表会同时破坏流式与测试；因此 Kit 的 `StepBar`/`FileResultCard`/`FailureCard` 以「结果栏」形式接在消息区下方，只在**最后一条助手消息**上出现（历史消息保留 HTML 版式），并且对同一条消息做了去重（HTML 不再重复画步骤/文件/重试）。
2. 会话列表仍是 `QListWidget` + token 样式的桥接实现（Kit 没有列表组件）；右侧 `更多` 菜单保留。
3. 用户消息没有做成参考图那样的圆角气泡：Qt 富文本表格不支持圆角，硬做会变成直角块，权衡后保留「角色 + 时间 + 正文」。
4. `QCheckBox` 开关外形是 Kit 原样（16px 方角），参考图是胶囊；要改必须动冻结的 `theme.py`。
5. 1280×720 下「本地模型库」约需滚动 138px、「GGUF 量化」约 86px（卡片骨架优先，文字未被裁切）。
6. 未实测：真实模型对话/停止、真实下载、联网搜索、插件启停（本机 `plugins=0`，逐页检查里这一项仍记「未测」）、量化全流程、进程重启后的持久化。
7. 性能相关：`_render_chat` 每次重绘会重建 Kit 结果栏控件（最多 1 个步骤条 + 2 张文件卡 + 1 张失败卡），流式过程中不触发重绘（走 `_append_live_token`），未见卡顿。

## 7. 复现命令

```powershell
cd <源码目录>
$env:QT_QPA_PLATFORM='offscreen'
py -3.12 -m unittest discover -s tests
py -3.12 tools/ui_redesign_verification.py .\verify
py -3.12 tools/ui_layout_smoke.py
py -3.12 -X utf8 tools/ui_screenshots.py .\shots --tag final --sizes 1280x720
```

对话专项（空状态/结果栏/失败卡/双模型，含 4 张截图）：`C:\Users\<用户>\Downloads\.kitmerge\chat_kit_smoke.py`（12/12 通过）。
