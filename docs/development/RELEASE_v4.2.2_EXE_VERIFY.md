# PerchLM v4.2.2 打包与实机验收报告（v4.2.1 验收 7 项修复）

日期：2026-12-22。源码：`C:\Users\<用户>\WorkBuddy\2026-12-22-12-42-36\work\src\PerchLM_v3.1.0_source`。

## 1. 产物

| 项目 | 内容 |
|---|---|
| exe 完整路径 | `C:\Users\<用户>\Downloads\PerchLM.exe` |
| 文件大小 | 118,969,001 字节（113.5 MB） |
| 版本号 | **v4.2.2**（标题栏、左下角均显示 v4.2.2） |
| SHA256 | `fdcc54b9ecb232e763d4bbe40b35dbb4cac297ce2c91c71a385173f3400eb7cd` |
| 构建时间 | 2026-12-22 23:02:26 |
| 完整性标签 | Medium（`icacls ... /setintegritylevel M`） |
| 品牌图标 | `PerchLM.ico`（透明版，四角 alpha=0）；`datas` 已新增 `('assets','assets')`，导航与空状态图标随包 |

配套：

| 文件 | 大小 | SHA256 |
|---|---|---|
| `PerchLM_v4.2.2_portable.zip` | 118,339,523 | `76a5d460c6ecb5fd79a99b103e74c4c22ae8d0d283245baf79ee537d1b763c07` |
| `PerchLM_v4.2.2_source.zip`（310 个文件，排除 build/dist/.git/__pycache__/ui_shots） | 32,114,188 | `5c242be0ca3a062abd907285f534643dab237fd2fb6780ff6795e5edbed43388` |
| `PerchLM_v4.2.2_SHA256SUMS.txt` | — | 含上面三条 |

## 2. 打包命令

```powershell
cd C:\Users\<用户>\WorkBuddy\2026-12-22-12-42-36\work\src\PerchLM_v3.1.0_source
py -3.12 -m unittest discover -s tests        # Ran 292 tests, OK
py -3.12 -m PyInstaller --noconfirm --clean PerchLM.spec   # Build complete, ~85 秒
```

## 3. 7 项验收问题：根因 → 修复 → 证据

| # | 根因 | 修复 | 实机/探针证据 |
|---|---|---|---|
| 1 模型选择器 | 可见的是 Kit `Composer` 自带芯片，构造写死 `models=("选择模型",)`；真实列表在隐藏的旧 `model_cb`，且没有默认选中、没有记住选择 | `refresh_model_list` 用真实模型灌 Kit 芯片；默认「当前激活→`config.last_model_path`→第一个」；选择走真实切换；`LibraryPage.models_changed` 刷新；空库引导去市场；选择写回 `last_model_path` | 实机：芯片 `模型：Qwen2.5-7B-…`，顶栏 `未连接 · 已选 Qwen2.5-7B-Instruct-Q4_K_M`；重启后仍为该模型。探针：`_options=['qwen2.5-1.5b-instruct-q4_k_m · 1.5B','Qwen2.5-7B-Instruct-Q4_K_M · 7B']`，选中 7B 时 switcher 收到真实 7B 路径；空库文案「还没有本地模型，去模型市场下载」 |
| 2 面板重复/被裁 | 旧右栏仍在 `QSplitter`（4 栏总宽 1463 > 1280）；另：`QStackedWidget` 中双模型页最小宽 1110，把整页顶出横向滚动条 | 旧右栏永久隐藏只留值；分栏改为 会话栏/对话区/旧栏(0)/Kit 抽屉；`setSizes([224,620,0,0])`、中栏最小 360；双模型页 `QSizePolicy.Ignored`；窄窗口（<1400）隐藏会话栏并释放其宽度、抽屉关闭时宽 0；模式芯片/回车提示在窄窗口让位 | 实机 1444×947（=1280 逻辑宽）：`05_advanced_drawer_1280.png`，抽屉 312 完整在右缘内，温度 0.70 / Top-P 0.90 / Top-K 40 / 最大长度 2048 / 重复惩罚 1.10 全部完整；离屏 1280×720 探针：page 宽 1000、`h-range 0..0`（无横向滚动）、splitter `[0, 684, 0, 312]`、drawer `x=688,w=312` 右缘 1000 |
| 3 市场描述 | Kit `ModelCard(name,vendor,meta,fit)` 无描述位，适配丢了 `m.summary` | 卡片插入 `Muted` 描述行（两行截断、tooltip 全文、点击看详情）；无描述用参数/量化兜底 | 探针：前 4 张卡 `has_summary_label: True`（1.5B/3B/7B/Coder 各自 summary 原文）；截图见 `09_market_desc.png`（离屏 1280 渲染） |
| 4 Markdown | 渲染层 `html.escape` 后直塞 QTextBrowser，无 Markdown 解析 | 新增 `perchlm/ui/pages/markdown_lite.py`（零依赖：标题/加粗/斜体/删除线/行内代码/代码块/列表/引用/分隔线/链接）；助手走它，用户原文+浮起底色；流式仍纯文本追加，完成时一次重绘 | 实机 `01_markdown_render.png`：`## 本周进展` 变大标题、`**重点**` 加粗、`-` 圆点列表、代码块、`>` 引用（修了自己发现的「引用显示 &gt;」问题） |
| 5 内部路径/英文状态 | `agent_execution` 把「暂存路径：…」写进步骤、回答尾带「结束原因：completed」 | `sanitize_visible_text()` 剥「结束原因/退出码/暂存路径/工作区」行，绝对路径换文件名；步骤条标签同样清洗；原始日志留在「运行详情」 | 实机 `02_internal_paths_hidden.png`：正文只有「正文写完了，文件已生成。」+ 文件卡「打开文件 / 打开所在文件夹」，无 `结束原因`、无 `staging`、无 `C:\Users`；`03_failure_card.png` 失败卡「这次没能完成」无路径 |
| 6 品牌图标 | `PerchLM.spec` 的 `datas` 未打包 `assets/`，exe 内 `assets/perchlm-icon-transparent.png` 不存在 | `datas` 加 `('assets','assets')`；空状态顶部加 44px 透明图标 | 实机 `08_empty_state_brand_1280.png`：导航左上角图标 + 空状态图标均可见；标题栏图标为 PerchLM 叶子 |
| 7 简洁模式 | 当前 config 的 `advanced_mode=true` 时启动即高级模式，且旧面板与抽屉同显（同 #2）；纯净关闭后并无泄漏 | 随 #2 收敛单一抽屉；顶部旧「当前接口」条永久隐藏；开关状态持久化 | 实机：简洁模式下无障碍树无「本轮约束」/「高级设置」/「当前接口」；重启后仍为简洁（config `advanced_mode=false`）；`06_simple_mode_1280.png`、`07_simple_mode_wide.png` |

相关探针汇总：`probe_fixes.py` 18/18，`probe_narrow.py` 显示无横向滚动，`probe_minwidth.py` 显示中栏最小宽 487；单测 292 项通过。

## 4. 实机冒烟流程

1. 关闭旧进程，拷贝新 exe 到 Downloads，设 Medium 完整性。
2. 用真实用户目录（`~/.perchlm`）启动 `C:\Users\<用户>\Downloads\PerchLM.exe`（v4.2.2 标题）。
3. 依次：对话页（简单模式）→ 切 3 个验收会话（Markdown / 内部信息 / 失败）→ 高级模式开 → 缩放窗口 → 高级模式关 → 新建对话看空状态与品牌图标 → 关闭 → 重启 → 验证选择与模式保持。
4. 截图：`C:\Users\<用户>\Downloads\PerchLM_UI改版2_基线_20261222\v4.2.2_验收证据\`（01–08，均为真实 exe 窗口截图，`win.getScreenshot()`）。

## 5. 老数据

- `config.json` 与基线备份仅差新增的 `last_model_path`（= 7B 路径）与既有 `agent_execution_mode`；`advanced_mode=false`。
- 测试用会话已清除，`chat_sessions.json` 已用基线备份恢复为原有 `sess_1`；`model_index.json` 两个模型（1.5B / 7B）仍在。
- 冒烟结束进程 0 残留。

## 6. 说明与未做项

- 「模型下拉展开」的弹出菜单是独立原生窗口，`win.getScreenshot()` 抓不到它（实机截图 `04_model_menu_open.png` 只有主窗口）；下拉内容由离屏探针读 `_options` / `_rebuild_model_menu` 验证为 2 个真实模型（名称+参数量）。
- 1280×720 逻辑尺寸在本机被应用最小高度钳到 1280×840（物理 1444×947），实机小窗口截图即此尺寸；纯 1280×720 的 splitter 几何由离屏探针另证。
- 本轮未做真实模型启动/对话（切换用注入的假 switcher 验证回调与落盘）；真实下载、联网、插件启停、量化仍未实测。
- 新增代码：`perchlm/ui/pages/markdown_lite.py`；修改：`chat_page.py`、`chat_view_builders.py`、`chat_message_rendering.py`、`market_page.py`、`library_page.py`、`main_window.py`、`config.py`、`PerchLM.spec`。
