# PerchLM v4.1.0 对话页 UI 改版验收报告

日期：2026-12-22。按用户 UI 任务书 + 补充验收核对表交付。**本报告区分实测通过、仅自动化、未测，不声称全部真实 UI 路径都已完成。**

## 1. 改造前基线（已完成）

- 回退点：git tag `ui-baseline-v4.0.3`（指向原 v4.0.3 提交 `be4ff77`）；原版源码备份：
  `C:\Users\<用户>\Downloads\PerchLM_UI改版_基线_20261222\PerchLM_v4.0.3_source_before_ui.zip`
  及解压副本 `before_source\`（截图脚本从该原版副本实际运行）。
- 用户数据只复制备份（原文件未移动/删除）：
  `...\PerchLM_UI改版_基线_20261222\user_data_backup\`，包含 `config.json`、`config\`、`chat_sessions.json`、`agents.json`、`updater_settings.json`、`classifier_stats.json`、`user_fewshot.json`，以及原始数据目录时间戳见基线记录。
- 改造前自动化基线（在 `before_source` 上实际运行）：
  `py -3.12 -m unittest discover -s tests` → **Ran 270 tests in 12.454s / OK**；日志 `baseline_tests.log`。
- 改造前截图（原版 v4.0.3 代码 + 合成会话，真实 Qt 字体）：`before_screenshots\`
  `success_advanced_off.png`、`failure_advanced_off.png`、`running_advanced_off.png`、`success_advanced_on.png`，`report.json`。
- 改造后截图：`after_screenshots\` 同名四张 + `report.json`（另外产出默认成功/失败/运行中/高级开/关，高级关即默认）。

## 2. 改动文件 / 映射表位置

| 文件 | 改动 |
|---|---|
| `perchlm/core/chat_modes.py` | 新增：`MODE_OPTIONS` / `options_for_mode` / `mode_from_options`（模式-开关映射）；`STATUS_LABELS` / `display_status` / `is_failed_status`（人话状态）；`parse_collab_content`（旧日志→人话步骤/最终正文/状态） |
| `perchlm/ui/pages/chat_message_rendering.py` | 用户/助手消息块（时间弱化）；思考默认折叠（改用 `_reasoning_expanded`）；来源可点击标题+域名列表；人话步骤条；原始日志“运行详情”折叠/复制；生成文件结果卡片（文件名/类型/大小/时间 + 打开文件/所在文件夹）；失败状态与重试链接；默认隐藏内部指标/判断有误，内部状态码替换为中文 |
| `perchlm/ui/pages/chat_page.py` | `set_advanced_mode` 分层控制；模式下拉与开关双向同步；模型下拉名称简化；附件状态缩短+tooltip；`openfile/openfolder/details/copydetails/retry_simple/retry_same/reason` 点击处理；`_retry_from_message`（简化重试关双模型+深度思考、保留原问题后退回 `_on_send`）；删除会话二次确认 |
| `perchlm/ui/pages/chat_view_builders.py` | 会话栏六按钮→“更多”菜单+右键菜单；模式选择行；高级开关组/文件输出/项目区/右侧参数栏可折叠；采样参数 tooltip；模型简名 |
| `perchlm/ui/main_window.py` | 硬件卡默认一句人话；详细参数/重新检测按钮仅在高级模式；高级开关同步 ChatPage；`高级模式` 标签精简 |
| `perchlm/core/config.py` | `APP_VERSION = "4.1.0"`（`advanced_mode` 原有默认 False/持久化保留） |
| `tests/test_chat_modes_ui_v410.py` | 新增 5 项纯函数测试：三模式映射、任一高级开关变自定义、状态中文、长文/普通消息解析、人话步骤 |
| `tools/ui_information_hierarchy_smoke.py` | 新增 UI 行为检查 + 前后同场景截图；兼容原版副本运行 |
| `tools/ui_layout_smoke.py` | 增加 1280×720 / 1920×1080 / 2560×1440 布局检查 |
| `tools/build_eval_cases.py`、`eval_cases/L03.json` | 上一版新增的定向长文题（v4.1.0 真机复用） |
| 文档 | `README.md`、`HANDOFF_PROGRESS.md`、`docs/developer/architecture_v400.md` 均补 v4.1.0；本报告 |

模式映射表：`perchlm/core/chat_modes.py::MODE_OPTIONS`；状态映射：同文件 `STATUS_LABELS`；运行摘要映射：`parse_collab_content`。

## 3. 验证表

| 项目 | 验证方式 | 结果 | 证据 |
|---|---|---|---|
| 全套自动化测试（不低于基线 270） | 自动化：`py -3.12 -m unittest discover -s tests` | **275/275 OK**（改造后） | 本报告与最终门禁输出 |
| 发布门（单测+fake+故障注入+UI+真实摘要） | `tools/release_gate.py --with-ui --real-eval-dir eval_results/v4.1.0_targeted` | **6/6 PASS** | 最终门禁日志/交付包 `eval_reports` |
| fake 网关 | fake/自动化 | **13/13 PASS** | release_gate 输出（详见最终包） |
| L03 真实长文路径（后端，非 UI 点击端到端） | 真实模型 Qwen2.5-7B+1.5B，3 次 | **3/3 completed / hard_pass / false_completed=0 / unintended=0 / delegation=0** | `eval_results/v4.1.0_targeted`，绑定 exe `64D25AFD…46723` |
| 高级模式默认关/隐藏项/打开恢复/持久化 | UI 行为检查（合成会话，真实 Qt 控件） | **通过**：default_right/endpoint/scope/advanced_widgets hidden=true；advanced_after_toggle=true；advanced_persisted=true | `after_screenshots/report.json` |
| 模式-开关双向同步 | UI 行为检查 | **通过**：默认 daily；online 勾选 web；手改 deep_think → custom；恢复 daily=true | 同上 |
| 失败“简化任务重试” | UI 行为检查（真实调用 `_retry_from_message`，`_on_send` 用探针替换避免真发请求） | **通过**：确实再次调用 `_on_send`、collab/deep_think 关闭、原问题保留 | 同上；`retry_keeps_prompt=true` |
| 会话菜单/删除确认 | UI 行为检查 + 假 QMessageBox 返回值 | **通过**：更多菜单含重命名/删除/导出/备份/导入；question 返回 No 不删、Yes 才删 | 同上 |
| 成功/失败/运行中/高级开/关截图 | UI 合成场景实拍（真实字体；**不是真实模型 UI 端到端**） | 截图全部生成；`errors=[]`；默认无内部日志/术语（截图人工查看） | `before_screenshots/`、`after_screenshots/` 各 4 张 |
| 布局 1280×720 / 1920×1080 / 2560×1440 | UI 冒烟（fresh profile，真实 Qt 布局） | **全部 chat h/v=0；全部 pages h_range=0；errors=[]**；另 1320×840/1256×669 h/v=0 | `ui_layout_smoke` 最终报告 |
| 旧 838×471 超小屏 | 同上 | chat h_range=18、v_range=26（不在任务书最小 1280 范围内）；记录未修 | 旧冒烟输出 |
| 普通问答/联网问答含来源/知识库问答/项目模式多文件/双模型协作/并排对比/搜索失败/模型未启动/验收未通过/中途停止的真实 UI 端到端 | 任务书要求逐项真实模型/受控实测 | **未逐项实际重跑：未测**（仅旧自动化/核心层 fake 13/13、后端 L03 真机、合成截图可证部分逻辑；无对应真实 UI 证据） | — |
| 文件/图片上传各状态、会话导出/导入/切换重启实机、125%/150% DPI 截图 | UI 实机逐项 | **未测**（原功能保留在代码/旧测试；本次未逐项截图/重启验证） | — |
| 步骤条逐项真实耗时 | 旧日志中无每步统一耗时字段 | **未显示每步时间**；步骤状态图标+文案已做，原始日志详情保留可查；不伪造耗时 | — |

## 4. 判定

- **已交付/已验证**：默认简洁与高级分层、模式/高级同步与持久化、用户/助手块、思考默认折叠、人话运行摘要/原始详情折叠复制、来源可点击列表、生成文件卡/打开位置、失败人话原因与两种重试入口、会话菜单与删除确认；275 单测、发布门 6/6、UI 布局/滚动/行为检查与前后截图均通过。
- **不能宣称全量通过的原因**：任务书第 3 节要求逐条真实/受控 UI 端到端（普通/联网/知识库/项目多文件/协作/并排、模型未启动/搜索失败/验收未通过/中途停止、上传/会话实机、DPI 截图）本次**没有全部实际执行**；步骤逐项耗时未从旧日志捏造；超小 838×471 仍有轻微横向滚动。以上按“未测/未完成+原因”列出，不阻塞交付用界面改版，但**阻塞按该验收任务书宣称“全部完成”**。
- 回退：原版 v4.0.3 可用基线 zip / tag 随时恢复；原用户配置和历史会话备份在基线目录，未曾移动或删除原始文件。
