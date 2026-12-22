# PerchLM v4.2.1 变更说明：UI Kit 合并完成

日期：2026-12-22。基线为 v4.2.0（UI 改版2 收尾）。本版只改界面层与字体/渲染细节，不动后端语义（策略化执行、验收门、硬件判定、下载、推理全部原样）。

## 1. 结构

- `perchlm/ui/theme.py` / `components.py` 仍为外部 UI Kit **原样**，数值一行未改。
- 新增 `perchlm/ui/kit_ui.py`：适配层，把页面里的 `label / Card / Badge / button / chip / PageHeader / EmptyState` 落到 Kit token 与 Kit 组件；旧 objectName（`Hint/CardSub/SectionLabel/SoftCard/PrimaryBtn/GhostBtn/ChipBtn`）在这里映射到 `Faint/Muted/SectionTitle/Panel/Primary/Ghost/Chip`。
- 删除 `perchlm/ui/legacy/`（`theme_legacy.py` + `components_legacy.py`），全站单一主题。
- 退役 `perchlm/ui/pages/extension_tab_builders.py`（5 个页签已在 `extensions_page.py` 用 Kit 重写，旧 mixin 无引用）。
- `icons_pkg.py` 默认颜色改取 Kit token，不再依赖旧主题。

## 2. 页面

| 页面 | 变化 |
|---|---|
| 模型市场 | 筛选条收成「搜索框 + 筛选胶囊 + 排序胶囊」一条；页眉右侧 Kit `HardwarePill`；卡片网格 2 列；下载队列卡改 Kit 面板 |
| 本地模型库 | 3 张概览小卡 + 模型列表卡（筛选行/表格/底部操作行）+ 推理服务卡 + 运行日志卡；修掉页眉按钮重复挂载 |
| GGUF 量化 | 3 张概览小卡 + 转换设置卡 + 进度与日志卡 |
| 实时资源监控 | 运行状态卡 + 六条曲线各一张卡片（标题/当前值/峰值走 Kit 文字与 token 线色）+ 当前快照卡 |
| 扩展中心 | 插件行改 Kit `PluginRow`（启用/设置信号接回原逻辑）；5 个页签用 `#Card` 分组、按钮统一 Kit；无插件时 Kit 空状态 |
| 系统与代理设置 | 8 张分组卡 + 5 个 `SwitchRow`；字段读写与保存逻辑未改 |
| 对话页 | 空状态改 Kit（居中标题 + 2×2 示例卡，点击只填提示词）；消息区配色 token 化；新增 Kit 结果栏（步骤条/生成文件卡/失败重试卡）；双模型视图加标题行与「导出对比」 |
| 入门指南 | `GuideSteps` 外包 Kit 卡；FAQ 收进卡；两个文档浏览器改深色 Kit |

## 3. 修掉的两个真实显示缺陷

1. **`▾ / ▸ / ▶` 显示成豆腐块**：Kit `qss()` 里 `* { font-family: … }` 会让 Windows 上的 Qt 不做逐字形回退。改为应用样式表时去掉这条声明，并用 `QFont.setFamilies([界面字体, "Segoe UI Symbol", "Segoe UI Emoji"])` 设应用字体（Kit 文件未改）。
2. **Kit `StepBar` 残影**：`set_steps()` 用 `deleteLater()` 换行，旧行在处理事件前仍可见，会叠出两套文字。改为先隐藏旧子控件再重建，相同步骤不重复重建。

## 4. 验证

- 单测：292 项通过。
- 逐页功能检查：32/33（未测项＝插件启停，本机未安装插件）。
- 布局冒烟：1280×720 / 1920×1080 / 2560×1440 无横向滚动、无裁切。
- 截图：24 张（3 分辨率 × 8 页），`errors: []`。
- 已知取舍：消息正文仍是 `QTextBrowser`（流式渲染契约），Kit 三件套在消息区下方结果栏；会话列表仍是 `QListWidget` + token 样式桥接；用户消息未做圆角气泡；`QCheckBox` 为 Kit 原样方角；1280×720 下库页/量化页需少量滚动。
