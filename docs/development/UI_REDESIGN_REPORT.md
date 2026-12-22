# PerchLM 全站 UI 改版交付报告（设计系统版 · v4.2.0）

日期：2026-12-22 · 版本 `APP_VERSION = "4.2.0"` · 分支 master

## 1. 基线（改前）

| 项目 | 内容 |
|---|---|
| 回退点 | git tag `ui-redesign-baseline-v4.1.2` |
| 源码备份 | `PerchLM_UI改版2_基线_20261222/PerchLM_v4.1.2_source_before_ui.zip` |
| 用户数据 | 只复制 `user_data_backup/`，原文件未动 |
| 自动化基线 | `py -3.12 -m unittest discover -s tests` → 292 tests OK |
| 改造前截图 | `before_shots/`：8 页 × 3 分辨率 = 24 张 |

## 2. 交付范围

- 设计 token：`perchlm/ui/theme.py`（背景三级 `#171918/#1C1E1D/#262A28`、暖白 `#F2F0EA`、次级 `#A9AEA9`、弱 `#868C87`、唯一强调墨绿 `#46A58A`、警告 `#D9A441`、错误 `#E5705F`、7% 白细线、圆角 9/12/16、字号 12/13/14/16/20、四态）
- 组件库：`perchlm/ui/components.py`（PageHeader / Card / SoftCard / Badge / chip / button / StatCard / EmptyState / Toast）
- 图标：`perchlm/ui/icons/*.svg` 27 个线条图标 + `icons_pkg.app_icon()` 品牌图标
- 外壳：232px 导航（品牌 + 图标导航 + 墨绿指示条 + 底部高级模式/版本）+ 每页统一页眉
- 8 页全部接入：市场、模型库、对话、量化、监控、扩展、设置、指南

## 3. 本轮补齐的遗留项（上一版报告列出的）

| 遗留项 | 处理 |
|---|---|
| 对话页模式/模型仍是下拉 | 改为 **chip + 弹出菜单**：`mode_chip` / `model_chip`，底层仍由隐藏的 `mode_cb` / `model_cb` 驱动，原有联动与模型切换逻辑不变 |
| 并排视图只换外层 | 左右两列改为 **等宽 Card**（模型 A/B 徽章 + 停止按钮 + 输出区），输入区合并为一张 InputCard |
| 扩展插件是表格行 | 改为 **插件卡片行**：图标 + 名称/版本 + 权限说明 + 「可信代码」徽章 + 状态 + 启用开关（开关直接启用/禁用并刷新） |
| 入门指南没有四步进度 | 新增 **四步进度卡**（下载模型 / 硬件体检 / 第一次对话 / 生成文件并验收），状态接真实数据：模型数、硬件是否检测到、会话数、导出文件数；每步「去这里」跳对应页；底部 4 条 **常见问题手风琴** |
| 市场没有「设为当前模型」 | 已下载卡片主按钮改为「设为当前模型」，走注入的 `library_page.start_model_by_path` 回调，成功/失败用 Toast 反馈 |
| 720p + 150% 对话偏挤 | 聊天选项区最小高度 84→44、输入框最高 96→78，chip 行与输入框贴合，停止按钮不再被裁 |

## 4. 改动文件

| 文件 | 改动 |
|---|---|
| `perchlm/ui/theme.py`（新） | token + 全站 QSS |
| `perchlm/ui/components.py`（新） | 组件库 |
| `perchlm/ui/icons_pkg.py`（新）+ `perchlm/ui/icons/*.svg`（新） | 图标 |
| `perchlm/ui/main_window.py` | 232px 导航、硬件概览条、字体注册、指南状态注入、市场回调注入 |
| `perchlm/ui/pages/market_page.py` | 页眉/搜索/芯片/排序/双列卡/空状态/下载队列卡/设为当前 |
| `perchlm/ui/pages/chat_page.py` | 页眉 + 分段切换 + chip 菜单方法 + 接口移入高级 |
| `perchlm/ui/pages/chat_view_builders.py` | 会话列、输入卡片、chip 行、并排两列卡片、配置区 |
| `perchlm/ui/pages/library_page.py` | 页眉、真实概览条、工具栏 |
| `perchlm/ui/pages/quantize_page.py` | 页眉、表单软卡、日志卡 |
| `perchlm/ui/pages/monitor_page.py` | 页眉、曲线配色、无模型/运行中提示 |
| `perchlm/ui/pages/extensions_page.py` | 页眉 + 插件卡片行 |
| `perchlm/ui/pages/settings_page.py` | 页眉、卡片间距、磁盘探测修复 |
| `perchlm/ui/pages/guide_page.py` | 页眉、四步进度、FAQ 手风琴 |
| `assets/*`、`PerchLM.ico` | 新品牌图标与各尺寸 PNG |
| `tools/ui_screenshots.py`、`tools/ui_redesign_verification.py`（新） | 截图与逐页验证工具 |
| `perchlm/core/config.py` | `APP_VERSION = 4.2.0` |

## 5. 截图

- 改造前 24 张：`before_shots/before_s1_{1280x720,1920x1080,2560x1440}_{0..7}_*.png`
- 改造后 **72 张**：`after_shots/after_s{1,1.25,1.5}_{1280x720,1920x1080,2560x1440}_{0..7}_*.png`，全部 `errors: []`

## 6. 自动化与布局

- 单测：**292 项通过**（命令 `py -3.12 -m unittest discover -s tests`）
- 布局冒烟：1320×840 / 1256×669 / 1280×720 / 1920×1080 / 2560×1440 下 library/chat/settings 横向滚动 = 0；838×471（低于要求下限）仍有横向滚动
- 逐页功能验证：`tools/ui_redesign_verification.py` → **32 通过 / 1 未测（共 33）**

## 7. 逐页功能验证（实际输出）

| 页面 | 检查项 | 结果 | 实测 |
|---|---|---|---|
| 全局 | 导航 8 项 + 品牌区 | 通过 | items=8 |
| 全局 | 232px 导航宽度 | 通过 | width=232 |
| 全局 | 导航切换页面 | 通过 | index=0 |
| 模型市场 | 模型卡片渲染 | 通过 | grid_items=41 |
| 模型市场 | 搜索过滤 | 通过 | after=1 before=41 |
| 模型市场 | 快速筛选：能流畅运行 | 通过 | fit_cards=12 / 41 |
| 模型市场 | 快速筛选：已下载 | 通过 | cards=2 expected=2 |
| 模型市场 | 空状态 | 通过 | widget=EmptyState |
| 模型市场 | 清除筛选 | 通过 | cards=41 |
| 模型市场 | 排序切换 | 通过 | 参数量从大到小 |
| 本地模型库 | 扫描 + 概览 | 通过 | rows=2；2 个模型 · 5.40 GB |
| 本地模型库 | 收藏切换 | 通过 | False→True |
| 本地模型库 | 删除二次确认（否） | 通过 | records 2→2 |
| GGUF 量化 | 校验提示 | 通过 | 非法源路径给出人话说明 |
| GGUF 量化 | 开始按钮 | 通过 | enabled=True |
| 实时监控 | 无模型/运行中切换 | 通过 | 两段文案按状态切换 |
| 实时监控 | 实时摘要 | 通过 | 真实采样 |
| 实时监控 | 六条曲线 | 通过 | 6 charts |
| 扩展中心 | 页签 5 个 | 通过 | 知识库/插件/MCP/协作/更新 |
| 扩展中心 | 插件卡片行 | **未测** | 本机未安装插件（plugins=0），启用开关未验证 |
| 设置 | 磁盘探测 | 通过 | 推荐 `E:\PerchLMModels` |
| 设置 | 保存并重新加载 | 通过 | font 13→15 重新 load 一致 |
| 入门指南 | 双页签 | 通过 | 2 tabs |
| 入门指南 | 四步进度真实状态 | 通过 | download/hardware/chat=已完成，file=待完成 |
| 对话 | 单模型视图 | 通过 | index=0 |
| 对话 | 切到并排 / 切回 | 通过 | 1 / 0，chip 选中态同步 |
| 对话 | 停止按钮初始禁用 | 通过 | enabled=False |
| 对话 | 模式/模型 chip | 通过 | mode=日常问答 model=选择模型 |
| 对话 | 模式联动（联网） | 通过 | mode=online & web=True |
| 对话 | 手改开关显示自定义 | 通过 | mode=custom |
| 模型市场 | 联网搜索 | 未测 | 需要网络 |
| 模型市场 | 真实下载/续传 | 未测 | 需要网络与目标文件 |
| 对话 | 真实发送/流式/停止 | 未测 | 需要启动本地模型 |
| 对话 | 并排双模型真实发送 | 未测 | 需要两个模型服务 |
| 量化 | 真实量化全流程 | 未测 | 需要 FP16 源模型与长时间运行 |
| 设置 | 进程重启后生效 | 部分 | 只验证保存后 `AppConfig.load()` 一致，未做进程重启 |

（完整机器可读版本：`逐页功能验证.json` / `docs/validation/ui_redesign/report.md`）

## 8. 顺手修掉的既有问题

1. 设置页每次打开报「磁盘探测失败」：`ModelLibraryService().discover_disks()` 不存在 → 模块级 `discover_disks()`。
2. 输入框内容全是 `□`：启动时字体未注册 + `main_window` 缺 `Path` import（异常被吞）→ 先注册雅黑/emoji 并选可用字体族。
3. 表单黑底纹：旧 QSS 给所有 `QWidget` 刷底色 → 只给窗口/页面容器上色。
4. 徽章被拉成长条：QSS padding 致 sizeHint 虚高 → 按字体实测收口。

## 9. 仍未验证（如实）

- 联网搜索、真实下载/续传、真实模型对话与停止、并排双模型真实对比、真实量化全流程（都需要网络或真实模型/长时间运行）。
- 插件启用/禁用开关：本机未安装插件，未实测。
- 进程重启后的配置持久化：只验证了保存后重新加载一致。

## 10. 结论

8 页统一设计系统、上一版遗留项全部补齐；292 项单测通过、32/33 逐页功能检查通过（1 项因无插件未测）、72 张多分辨率/多 DPI 截图齐备，并已打包进 `PerchLM.exe` v4.2.0。
