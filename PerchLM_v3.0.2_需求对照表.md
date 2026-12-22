# PerchLM v3.0.2 需求对照表

> 对应《PerchLM 外部 AI 修复任务书 v3.0.1》。状态：🟢 做到 / 🟡 部分做到 / 🔴 没做。
> 第三轮：补 P0-1 顶部横幅、P0-2 项目模式接阶段机、第 11 条屏幕适配。
> **第四轮（本轮）：补 P0-3 / P1-5 / P1-6 / P1-7 / P1-8 / P2-9 / P2-10，11 条全部标 🟢。**
> **第五轮：真机试跑双模型 + 联网 + 项目模式后修的 4 个问题（降级状态、脚本失败提示、搜索二次召回、复核员提示词），见文末“第五轮修复”。**
> **第六轮：温网试跑发现 1.5B 子模型把协议 JSON / 截断 JSON 当回答交回，已加子模型回答清洗与失败判定。第七轮（软件自己兜住）：子模型改说人话、旧工作区可直接复用。第八轮：预搜索质量兜底 + 通用助手恢复继承全部工具。第九轮：按实际启动上下文（如 -c 2048）约束智能体预算，防止小上下文 HTTP 400。第十轮：启动时自动清理强制退出残留的孤儿 llama-server。第十一轮：工作区交付验收（点名文件必须本轮写入、脚本必须成功运行；不通过自动补做一次，仍不通过标 incomplete，不再假 completed）。第十二轮：重复工具调用先提醒两次再停；交付验收/补做也覆盖 fallback 结果（共 208 项测试）。**
> 证据路径相对源码根 `PerchLM_v3.0.2_source/`，行号是当前源码行号。

| # | 要求 | 状态 | 证据（文件:行） | 人话 |
|---|---|---|---|---|
| P0-1 | 本轮要求 / 历史 / 长期记忆分层；UI 顶部或状态区能看到本轮要求 | 🟢 | `perchlm/core/conversation_state.py:84` `RequestScope.describe()`；`perchlm/ui/pages/chat_page.py:675` `scope_banner`；`:1175` `_refresh_scope_banner`；`:1197` `_on_clear_turn_scope`；`:1275` / `:2459` 建 scope 后刷新 | 每轮单独生成只读快照；换主题不继承旧字数/格式/主题，只有“重写一篇 / 上面那个议题 / 继续上面的讨论”才继承；长期记忆只在明确说“记住 / 长期记住 / 以后都按这个”时写入。顶部常驻横幅显示 describe 全文 + 长期记忆条数 + “查看记忆（N）”“清除本轮约束”两个按钮。 |
| P0-2 | 文章 / 报告 / PPT 走固定阶段机，不全部交给自由 AgentLoop | 🟢 | `perchlm/core/response_contract.py:343` `LongformWorkflow`；`:284` `should_use_longform()`；`perchlm/ui/pages/extensions_page.py:440` 路由（不再排除 workspace）；`:753` `_save_longform_to_workspace`；`:1874` `current_request=goal`；`perchlm/ui/pages/chat_page.py:1640` 工作区已落盘不重复导出 | 阶段机 = 解析需求 → 检索 → 提纲/摘要 → 主模型写作 → 自检 → 交付；StageTrace、最多重试 1 次、可取消。项目模式同样走阶段机，成功后按请求推断 .docx / .pptx / .md / .txt 生成到工作区并走验收门，最终回答追加 `【已生成文件】路径`；失败保留正文并提示。普通单模型聊天仍直接流式回答（生成文件前同样过验收门）。 |
| P0-3 | 模型输出 / 工具协议硬约束：优先 JSON schema / grammar；不行就解析 → 修复 → 最多重试 1 次 | 🟢（本轮补强约束） | `perchlm/core/tool_agent.py:37` `AGENT_STEP_RESPONSE_FORMAT`（json_schema：thought / content / tool_call）；`:350-351` 主智能体请求带 `response_format`；`:384` 服务端不认就记住并自动去掉重试；`:496` 主智能体 `strict_json=True`；`:354-378` 解析失败“修复重问”最多 1 次，仍失败明确抛错；`perchlm/core/inference.py:243` 上下文默认值 | 主智能体现在发 `response_format: json_schema`，llama.cpp server 会把它编译成 grammar 做受限解码；老服务端（HTTP 400 提到 response_format/json_schema/grammar）自动降级为“提示词协议 + 修复重问 1 次”，不会因为强约束挂掉。`thought/tool_call` 只取 content；重复工具、步数上限、取消、超时各有明确状态。 |
| P0-4 | 文件与最终回答验收门 | 🟢 | `perchlm/core/response_contract.py:88` `extract_deliverable_text`、`:155` `validate_final_answer`、`:241` `validate_generated_file`；`perchlm/core/document_files.py:355` `generate_document`、`:428` `os.replace` 原子落盘；`perchlm/ui/pages/chat_page.py:3504` `_auto_export_message` | 生成前验收正文（非空、不是 JSON / 错误文本、含 thought 拒绝、主题匹配、无旧主题、字数达标）；先写同目录隐藏临时文件，python-docx / python-pptx 重新打开验收通过才原子改名；文件名带时间戳不覆盖旧成果；只有 `completed` 且回答有效才自动生成文件。 |
| P1-5 | 模型预检与能力适配：endpoint 健康检查、上下文/显存、按模型调 prompt 预算与 max_tokens、统一适配 llama.cpp/OpenAI-compatible/Ollama、备用模型 | 🟢（本轮新增） | `perchlm/core/model_capabilities.py:145` `read_gguf_metadata`（真读 GGUF 头）、`:188` `detect_model_capabilities`、`:255` `plan_context_budget`、`:300` `check_endpoint_health`、`:419` `OllamaAdapter`（/api/tags + /api/show）、`:499` `make_endpoint_adapter`、`:512` `build_fallback_chain`；`perchlm/core/inference.py:303` `apply_hardware_recommendation` 用能力表算 context/prompt/max_tokens；`perchlm/ui/pages/extensions_page.py:414` 请求前健康检查、`:1806` `_agent_budget_kwargs`；`perchlm/ui/pages/chat_page.py:1466` 传预算、`:2569` Ollama 自动选模型；`perchlm/ui/pages/library_page.py:454` Ollama 服务可用即可选、`:597` 主模型失败切备用；`perchlm/ui/pages/settings_page.py:130-161` 守护/备用/Ollama/安全配置、`:279` Ollama 检测按钮 | GGUF 元数据读 `*.context_length`（Qwen2.5 = 32768、Llama-3.2 = 8192），与硬件推荐、用户指定三者取小算 context；prompt 预算从固定 5200 改为按上下文（约 2500–12000 字符），max_output 也按上下文（768 → 2048/4096）。`check_endpoint_health` 会报“连接拒绝 / 401 / 503 加载中 / 模型不在列表 / 可读中文”。Ollama 走 `/api/tags` `/api/show` 查模型与上下文，对话接口填 `http://127.0.0.1:11434/v1` 时自动用第一个已安装模型 tag。主模型启动失败按设置里的备用模型列表只切本机真实存在的文件，不下载。**显存**仍靠硬件推荐卡 + 双载预检，没有逐模型显存精确估算。 |
| P1-6 | 运行时守护：启动失败、端口占用、进程残留、显存不足、超时；重启/提示/安全退出 | 🟢（本轮新增） | `perchlm/core/runtime_guard.py:20` `RuntimeGuard`、`:78` `_restart`、`:118` `poll`；`perchlm/core/inference.py:387-395` 端口被占用自动换空闲端口（`auto_port`）；`perchlm/ui/pages/library_page.py:72` 创建守护、`:678` 每秒 `poll()` 并更新状态/通知接口；`perchlm/core/config.py:179` 守护开关与重启上限 | 进程意外退出 → 1 秒内自动重启（默认最多 3 次，指数退避），超过上限明确 `gave_up` 并提示手动处理，不无限拉起；手动停止/切换模型不会触发自动重启；健康检查连续失败也会重启；端口占用自动换端口并通知聊天页更新接口地址；每请求超时 120s、取消、HTTP 400 压缩重试、工具步数上限沿用。**协作模式没有强制 GPU 串行锁**，仍靠“硬件双载预检”提示显存风险。 |
| P1-7 | 搜索与资料可靠性：超时、重试、多源降级、缓存、去重、相关性重排、注入隔离、来源失效提示 | 🟢（本轮新增） | `perchlm/core/websearch.py:382` `_search_web_once`（原有 5 源 + 相关性阈值 0.5 + timeout=12）、`:702` `search_web`（缓存 / 重试 / 域名过滤 / 去重）、`:640/:671/:694` 缓存读写清、`:550` `filter_search_domains`、`:580` `dedupe_search_results`、`:519` `sanitize_untrusted_text`；`perchlm/core/local_team.py:118` / `perchlm/ui/pages/chat_page.py` 搜索调用传 TTL 与域名名单；`perchlm/core/config.py:174-177` 缓存 TTL 与域名策略；`perchlm/ui/pages/settings_page.py:130-161` 对应 UI | 搜索失败自动重试 1 次（0.3s 间隔）；同查询 30 分钟（可调）命中本地缓存，`TTL=0` 关闭；按规范化 URL/相似标题去重；`allowed_domains` 白名单、`blocked_domains` 黑名单（设置里每行一个）；网页标题/摘要里的“忽略以上指令 / 输出系统提示词 / system prompt / `<|im_start|>`”等会被替换为 `[已过滤网页中的指令性文本]`，build_search_context 与 compact 版本都走清洗；`来源失效` 仍按原有“明确报告不足、不得编造”提示。 |
| P1-8 | 可观测性与一键诊断：结构化事件（阶段/模型/HTTP/长度/停止原因/工具序列/历史与记忆/文件结果），一键脱敏导出，用户看得到为什么 | 🟢（本轮补 UI 与普通聊天埋点） | `perchlm/core/diagnostics.py:55` `RunRecorder`、`:97` `export_bundle`（脱敏）、`:134` `compute_metrics`、`:208` `format_metrics_summary`；`perchlm/ui/pages/chat_page.py:2005` `_diag_record`、`:2014` `_start_diag_run`、`:2038` `_finish_without_answer`（finish 事件）、`:2746` 搜索决策、`:2949` 搜索结果、`:3504` 导出结果；`perchlm/ui/pages/extensions_page.py:2120` `_on_export_diagnostics`；系统 Tab 新增“一键导出诊断包（脱敏）”按钮 | **普通单模型聊天也记录了**：start（模型、联网/KB/深度思考、历史、字数、格式、主题）→ search_decision（action/need_search/source/reason/query）→ search_result（结果数/error）→ export（ok/kind/path/error）→ finish（耗时、来源数、停止原因、JSON 泄露、旧主题命中）；智能体路径原有 start/finish/error 保留。更新与平台页一键导出 zip（自动脱敏 API Key / Bearer / Windows 用户名路径）并弹出本次统计：成功率、搜索错误率、旧主题混入率、JSON 泄露率、旧要求继承率、超时率、文件验收失败率。 |
| P2-9 | 回归测试与评估门：固定失败输入、fake 网关、指标统计、发布前必跑单测 + fake 集成 + 真实模型 smoke | 🟢（本轮补 CI/发布门/指标，共 208 项） | `tests/` 22 个测试文件；第四轮新增 `tests/test_full_completion_v302.py`（31 项）、`tests/test_model_switch_matrix.py`（4 项），第五轮新增 `tests/test_failure_recovery_v302.py`（11 项），第六轮新增 `tests/test_subagent_protocol_guard.py`（8 项），第七轮新增 `tests/test_collab_roles_autowork.py`（9 项），第八轮新增 `tests/test_search_quality_retry.py`（3 项），第九轮新增 `tests/test_runtime_budget_bounds.py`（6 项），第十轮新增 `tests/test_orphan_cleanup.py`（4 项），第十一轮新增 `tests/test_workspace_deliverable_gate.py`（7 项），第十二轮新增 `tests/test_repeated_call_nudge.py`（2 项）；`tools/fake_gateway_acceptance.py`（13 检查）；`tools/release_gate.py`（单测 + fake 网关 + 可选 UI 冒烟，失败返回非 0）；`tools/metrics_report.py`（从 runs.jsonl 汇总指标）；`.github/workflows/ci.yml`（Windows + Ubuntu，Python 3.12，pip install、单测、fake 网关、指标报告） | `unittest discover` **208 项全绿**；fake 网关 13/13；新增“换模型专项”：1.5B/7B/3B 的 context 与 prompt 预算不一样、GGUF 元数据覆盖默认值、主模型失败用本机备用模型、Ollama 模型列表/能力；`release_gate.py` 本地一条命令跑整套，CI 在 push/PR 自动跑。**真实 1.5B/7B 模型 smoke**：用户按测试题实际跑过（见第五、六轮），暴露的问题已修；自动回归仍靠 fake 网关 + mock writer。 |
| P2-10 | 安全与权限边界：workspace 路径隔离、命令/写删权限、备份撤销、网页/文件不能提权、敏感配置不进日志 | 🟢（本轮补命令/域名/环境策略） | `perchlm/core/workspace_tools.py:39` `build_workspace_tools(..., python_scan=True)`、`:156` 静态检查拒绝、`:126-129` 覆盖前备份、`:144-145` 只跑 `.py`；`perchlm/core/security_policy.py:54` `scan_python_source`、`:64` `safe_subprocess_env`、`:79` `interpreter_allowed`；`perchlm/core/websearch.py:550` 域名白/黑名单；`perchlm/core/config.py:175`/`:186` 策略开关；MCP 写操作仍弹窗确认 | 工作区路径逃逸拒绝（`../`、绝对路径、符号链接 resolve 后校验）、只跑 `.py`、只允许 python/python3/py 解释器；运行前静态扫描：`subprocess/os.system/os.popen/socket/urllib/requests/ctypes/eval/exec/compile/__import__/pickle/shutil.rmtree/winreg/绝对路径 open` 直接拒绝并报可读原因（设置里可关，默认开）；子进程环境只传白名单，不把 API Key / Token / 代理密码给模型脚本；搜索可设域名白/黑名单；敏感配置仍用脱敏的 `redact_text` 不进诊断包。**不是操作系统级沙箱**，静态扫描也挡不住刻意混淆，文档继续这么写。 |
| 11 | 屏幕适配：窗口 / 关闭最小化按钮别跑出屏幕；切模块内容别被裁切 | 🟢（第三轮新增） | `perchlm/ui/layout_utils.py:28` `clamp_size`、`:85` `fit_window_to_screen`、`:111` `fit_dialog`、`:147` `make_scrollable`、`:163` `SizedScrollArea`；`perchlm/ui/main_window.py:158` / `:180` / `:204` / `:306`；`perchlm/ui/pages/chat_page.py:675` 横幅、`:855` 选项区滚动；扩展每个 Tab 包滚动；`tests/test_layout_and_project_longform.py`；`tools/ui_layout_smoke.py` | 窗口按当前屏幕可用区 0.92 限幅居中（1707×1067 → 1320×840、911×512 → 838×471），不再写死 1320×840 把系统标题栏顶出屏幕；导航 150–196 可缩换行；顶部栏两行；8 个页面各包 `QScrollArea`；对话选项区矮窗时只滚它自己，消息区和输入框始终可见；扩展各 Tab 独立滚动；所有对话框 `fit_dialog`；监控图最小高 140→110。 |
| 12 | 聊天区滚动：生成时跟着往下走（除非用户往上翻）；每次打开停在最新对话 | 🟢（第五轮新增） | `perchlm/ui/pages/chat_page.py`：`_chat_stick_bottom` / `_on_chat_scrollbar_value_changed` / `_scroll_chat_to_bottom` / `_schedule_chat_scroll_to_bottom` / `_scroll_chat_to_latest`；`_render_chat` 用粘底状态而非“临时 value 贴底”判断；`showEvent`、`_switch_mode`、`_load_sessions`、`_on_session_selected`、`_create_new_session` 强制贴底；`tools/ui_scroll_smoke.py` | 用户在底部时每个 token 追加和整页重绘都跟随到底；手动上翻（离底部 >4px）后暂停跟随、保留阅读位置，滚回底部自动恢复；内容增长后 `QTimer.singleShot(0)` 等 Qt 更新滚动范围再贴底，修掉 “maximum 晚一拍 → 停在原地”；发送新消息强制恢复跟随；打开对话页/切换会话/新建对话/从并排对比切回都停在最新一条消息。离屏 Qt 实测 `scroll smoke: PASS`。 |

## 最近两轮跑过的验证

```text
py -3.12 -m unittest discover -s tests      → Ran 208 tests … OK   （123 旧 + 35 新 + 11 第五轮 + 8 第六轮 + 9 第七轮 + 3 第八轮 + 6 第九轮 + 4 第十轮 + 7 第十一轮 + 2 第十二轮）
py -3.12 tools/fake_gateway_acceptance.py   → SUMMARY: 13/13 PASS
py -3.12 tools/ui_layout_smoke.py <outdir>  → errors: []（离屏 Qt，逐页截图）
py -3.12 tools/release_gate.py              → RELEASE GATE SUMMARY: 2/2 PASS
```

- 1320×840：八个页面外部滚动条 `v_range=0`；对话选项区 `v_range=0`。
- 1256×669（1366×768 @100% 窗口）：页面可完整放下；对话选项区内部滚动（`v_range=118`），消息区与输入框仍可见。
- 838×471（模拟 911×512 逻辑可用区 / 1366×768 @150%）：各页面、各 Tab 有滚动条可滚到底；对话页需横向滚动（最小宽约 852）；窗口尺寸由可用区限幅，标题栏不再被顶出屏幕。
- 打包后：新 exe 设置 Medium 完整性标签；隔离 `USERPROFILE` 启动 12 秒存活、自动写入 `.perchlm`（config / chat_sessions / model_index），无 `logs/crash.log`。哈希见同目录 `PerchLM_v3.0.2_SHA256SUMS.txt`。

## 实话实说（残留）

- **真实 1.5B / 7B 模型 smoke**：用户已经用 Qwen2.5-7B 主模型 + 1.5B 子模型实跑了 F1、温网、美网、法网四道测试题（暴露的问题已修）；自动化回归仍是 fake 网关 13/13 + 单测 208 项 + 离屏 UI 冒烟。
- **显存**没有逐模型精确估算：用硬件推荐卡 + 双载预检提示；协作模式没有强制 GPU 串行锁。
- P0-3 走的是 llama.cpp `response_format` json_schema（server 端编译成 grammar）；极端老版本不认时会降级为提示词协议 + 修复重问，不是“永远有 grammar”。
- P2-10 的 Python 静态扫描是字符串级规则，不是 OS 沙箱，无法挡住刻意混淆；需要强隔离请用虚拟机/容器。
- 极小屏（逻辑宽 < 900）下对话页要横向滚动，但不会再直接裁掉内容或让按钮点不到。

## 第五轮修复（真机试跑暴露的问题）

1. **降级直答不再伪装 completed**：工具循环没有正常收尾、应用改用预搜索资料直接答时，`stopped_reason="fallback"`；聊天页警告“任务未确认完成、未自动生成文件”，诊断如实记录；自动导出只在 `completed` 时发生。
2. **脚本失败要先改再跑**：`run_python_file` 退出码非 0 改为 `ok=False`，错误里带 `exit_code`、stderr 和“先用 write_file 修改脚本再运行，不要重复运行同一个未修改的脚本”；`AgentLoop` 不再自动重试 `run_python_file`；项目模式提示词提醒不要写跨行单引号 f-string。
3. **搜索去修饰词二次召回**：`expanded_search_queries` / `search_web_expanded` 把“赛季 / 年度 / 今年 / 目前 / 最新”去掉再搜一次并合并去重；预搜索和 `web_search` 工具都走它。实测 `2026年F1赛季车手总冠军` 现在能召回“安东内利加冕最年轻世界冠军”的片段。
4. **复核员提示词加强**：必须先核对本轮搜索资料或调用工具，找不到证据就明确说“无法确认”，不得只回“一致”；但 `verified` 字段仍由模型自填，应用不做自动盖章（1.5B 复核员能力有限）。
5. **聊天区滚动**（第五轮追加）：流式生成自动跟随底部，用户上翻时不拉回、回底恢复；打开对话页 / 切换会话 / 新建对话 / 从并排对比切回都停在最新消息（`tools/ui_scroll_smoke.py` PASS）。

验证：208 项单元测试全绿（新增 `tests/test_failure_recovery_v302.py` 11 项 + `tests/test_subagent_protocol_guard.py` 8 项 + `tests/test_collab_roles_autowork.py` 9 项 + `tests/test_search_quality_retry.py` 3 项 + `tests/test_runtime_budget_bounds.py` 6 项）、fake 网关 13/13、`release_gate.py` 2/2 PASS、真实搜索自检能召回 Kimi Antonelli 加冕片段。证据行号见 `CHANGES_v3.0.2.md` 第 8 节。

## 第六轮修复（温网试跑暴露：子模型协议文本当回答）

温网那道题主模型把任务委派给“通用助手（1.5B）”，子模型返回了被截断的协议 JSON：`{"thought":"简短思考","content":"依据2026年温网男单冠军、…`。它被当成“成功结果”交给主模型，主模型又原样重试同一个 `delegate_task`，触发 `repeated_tool_call` → fallback，工作区文件没有写。修复：

1. `perchlm/core/subagents.py` 新增 `subagent_deliverable_text()`：子模型最终文本是 JSON 对象/围栏时用 `extract_deliverable_text` 只取 `content` 正文；截断 JSON、只有 `thought`、只有 `tool_call` → 返回空串，`_run_subagent` 记为失败（`ok=False`，明确提示“子模型返回未完成 JSON/工具协议文本，请调整委派或改用复核员/资料检索员”），不再把协议垃圾当成功结果交给主模型。
2. 新增 `tests/test_subagent_protocol_guard.py` 8 项（完整 JSON 提取、截断 JSON 拒绝、只有 thought 拒绝、tool_call 拒绝、自然语言保留、正文里提到 thought 不误杀、fenced JSON、源码确实调用守卫）。
3. ~~提醒用户改角色/清空工作区~~ → 已在第七轮改成软件自己解决，见下节。

验证：208 项单元测试全绿、fake 网关 13/13、`release_gate.py` 2/2 PASS。`CHANGES_v3.0.2.md` 第 10 节有同样记录。

## 第七轮修复：不该让用户“改角色 / 换空工作区”，软件自己兜住

用户指出：发布时不能要求用户选对子模型角色，也不能要求删掉有用旧文件。已改成软件侧解决：

1. **复核员/资料检索员自动带 web_search；通用助手保持 tools=[] 继承全部父工具**：`make_simple_subagent` 只在预置工具非空（researcher / reviewer）时追加 `web_search`；`通用助手` 的 tools 保持为空 → `SubagentManager` 会继承全部父工具（`web_search`、`write_file`、`run_python_file` 等都有）。通用助手提示词也明确“需要外部事实时先用 web_search 核对给定资料或自行检索；给出结论附上依据”。（第八轮修正：之前给通用助手塞 tools=["web_search"] 反而限制成只剩搜索，见下节。）
2. **子模型改说人话**：`LocalAgentModel` 非 strict（子智能体）的提示词从“只输出 JSON 对象”改成“信息足够时直接用自然语言回答，不要 JSON / thought 外壳；只有确实调用工具时才输出 JSON”，`_tool_prompt()` 无工具时也提示自然语言。主智能体 strict 的 JSON 协议不变。
3. **失败文案不再让用户换角色**：`_run_subagent` 协议文本被拒时提示“请换一种更具体的委派任务，或由主模型直接完成；不要原样重复同一个委派。”
4. **旧工作区直接复用**：项目模式提示词明确“工作区里可能已有用户正在用的旧文件（不要删除）；同名文件可直接覆盖，程序会自动备份旧文件，也可先 read_file 查看再改。” 不再要求新建空文件夹；`write_file` 覆盖前已有 `.perchlm_backups` 备份。
5. 新增 `tests/test_collab_roles_autowork.py` 9 项（角色工具继承、非 strict 自然语言提示、strict 保持 JSON、失败文案不要求换角色、项目提示复用旧文件等）；当时共 **186 项**（后续追加到 208 项）。

验证：208 项单元测试全绿、fake 网关 13/13、`release_gate.py` 2/2 PASS。`CHANGES_v3.0.2.md` 第 11 节有同样记录。

## 第八轮修复（美网试跑：预搜索只回 1 条泛结果 + 通用助手被改窄）

现象：预搜索只返回 1 条“2026年_百度百科”（搜索源抽风）；1.5B 通用助手凭记忆编出“德约科维奇/纳达尔”，主模型据此写了错误 `data.json`；随后主模型把“写 summarize.py 并运行”委派给通用助手，但上一轮给通用助手塞了 `tools=["web_search"]`，反而把它限制成只剩搜索、不能写/跑文件 → 重复委派 → fallback。

1. **恢复通用助手继承全部父工具**：`make_simple_subagent` 改回 `if include_web_search and tools and ...`；reviewer/researcher 加 `web_search`；assistant tools 保持 `[]` → 继承 `web_search / write_file / run_python_file` 等全部父工具，能真正写文件、跑脚本。
2. **预搜索质量兜底**：`expanded_search_queries` 增加“去年前缀”变体（`2026年美网男单冠军` → `美网男单冠军`）；`run_agent_presearch` 评估结果质量（是否通过相关性过滤、条数、相关度），差（fallback / 少于 2 条 / 相关度 <0.34）就等 0.6s 重试一次，取两次里更好的；低相关上下文警告加强为“无关就说未查到，不要用记忆补”；预搜索给模型的上下文从 3 条提到 4 条（第 4 条常才是“3:1 夺冠”这类关键结果）。
3. **实测**：同一份美网预搜索修复后返回 5 条相关结果（兹维列夫夺冠、谢尔顿、3:1），`fallback=False`、`attempts=1`。
4. **旧文件**：失败那轮把 `data.json` 覆盖成了错误内容（程序已自动备份到 `.perchlm_backups/data.json.20261222_014005_943957.bak`，512 字节的旧版还在，旧文件没丢）。
5. 新增 `tests/test_search_quality_retry.py` 3 项（坏→好重试、好→不重试、全坏低相关警告）；当时共 **189 项**（后续追加到 208 项）。

## 第九轮修复（法网试跑：实际启动上下文是 2048，却按模型标称 32768 给 12000 字预算）

现象：预搜索这次正常，返回 5 条法网正确结果（兹维列夫、科博利、3-2），但工具循环第一步就 `error`，应用用预搜索资料 fallback 出正确摘要。诊断：硬件推荐成了“1B-3B / 安全上下文 512-2048”，模型以 `-c 2048 -ngl 8` 启动、接口变成 `11436`；而对话页按 GGUF 标称上下文（32768）算出的智能体提示词预算是 12000 字符 → llama-server HTTP 400 → 工具循环直接报错。

根因有两部分：① 上一轮强制结束旧 PerchLM 进程时留下了孤儿 `llama-server.exe`（PID 28516，`-c 4096 -ngl 20`，占着 11435 端口和约 3GB 显存），新进程只能用 11436、硬件推荐降到 2048 —— 已手动结束这个孤儿进程；② 软件自己的问题：聊天页/扩展页计算智能体预算时只按模型标称上下文，没有用模型库**实际启动**的 context / prompt / max_output 预算。

1. `model_capabilities.py`：`plan_context_budget` 的提示词下限从 2500 字降到 1200 字（2048 上下文下算得 2304 字，不再被抬到 2500）；新增 `resolve_agent_budget(caps, runtime_context_size, runtime_prompt_budget, runtime_max_output_tokens)`，把实际运行时的上限再取小。
2. `tool_agent.py`：`LocalAgentModel.max_prompt_chars` 下限 2500→1200；HTTP 400 压缩上下文从 `max(3200, 预算-1500)` 改为 `max(1200, 预算-1500)`（旧写法在小预算时反而把提示词放大到 3200）。
3. `library_page.py`：启动成功 / 备用模型成功时 `_remember_runtime_budget(cfg)` 把实际 context/prompt/max_output 记到共享 config；停止 / 启动失败时清掉；`chat_page.py` 与 `extensions_page.py` 计算智能体预算时用 `resolve_agent_budget(..., runtime_*)` 取小。
4. 新增 `tests/test_runtime_budget_bounds.py` 6 项（2048 上下文预算 ≤2500、运行期上限取小、模型接受 2304 字符预算、library 记住/清空预算、对话页/扩展页读取 runtime 预算、400 压缩不再放大）；共 **208 项全绿**。

验证：`unittest discover` **208 项全绿**、fake 网关 13/13、`release_gate.py` 2/2 PASS。孤儿 llama-server 已清理，端口 11435 / 显存已释放。

## 第十轮修复：启动时自动清理孤儿 llama-server

用户问“下次执行完还会有进程残留吗”。查证：正常关闭走 `closeEvent → scheduler.stop()/extensions_page.shutdown_agent()/chat_page.shutdown_arena()`，子模型在 `_AgentWorker.run` 的 finally 里 `server.stop()`，不会有残留；**但程序被强制结束（任务管理器/Stop-Process）时，PyInstaller 拉起的 llama-server 子进程会成为孤儿**，继续占端口和显存（前面 28516 就是这么来的）。已加软件兜底：

1. `perchlm/core/inference.py` 新增 `cleanup_orphan_llama_servers(api_key)`：按进程名 `llama-server` + 命令行 `--api-key` 与本机 `config.api_key` 完全一致 + 父进程不是活着的 PerchLM（真孤儿）三个条件筛选，先 terminate，2 秒不退再 kill。不会误杀用户自己启动的其它 llama-server，也不会碰另一个正在运行的 PerchLM 的模型服务。
2. `perchlm/ui/main_window.py` 在 `AppConfig.load()` 之后、`HardwareDetector()` 之前调用它——先清理再检测硬件，避免又被残留进程把显存/上下文判低。
3. 新增 `tests/test_orphan_cleanup.py` 4 项（只清本机 api_key 的孤儿、活着 PerchLM 的子进程不动、其它 key/非 llama 不动、空 key 不动、terminate 失败会 kill、main_window 在硬件检测前调用）；共 **208 项全绿**。
4. 验证：`unittest discover` **208 项全绿**、fake 网关 13/13、`release_gate.py` 2/2 PASS。

## 第十一轮修复（温网女单试跑：只写对 data.json 却标 completed）

现象：温网女单 7B 主 + 1.5B 通用助手。预搜索 5 条正确（诺斯科娃/21岁/捷克/2-1 穆霍娃），共委派 2 次，`data.json` 02:01:33 已写入正确值（champion 诺斯科娃、age 21、country 捷克）；但 `summarize.py` 还是 1:10 的旧 F1 文件、`README.md` 不存在、脚本没运行，界面却 `completed`（实际委派 2 次）。主模型第 3 步又委派子模型“复核”，第 4 步见信息一致就直接回最终答案，没做 summarize.py/README/run，程序也没有验收。这是假 completed。

修复（工作区交付验收）：

1. 新增 `perchlm/core/workspace_acceptance.py`：`requested_workspace_files(request)` 提取用户点名的文件（data.json / summarize.py / README.md 等）；`snapshot_workspace_files` 记录本轮开始前的 mtime/size/sha1；`evaluate_workspace_deliverables(workspace, request, before, steps)` 检查：每个点名文件存在且本轮指纹变化（创建或更新）、点名的 `.py` 在本轮 steps 中有 `run_python_file` 且 `ok=True`；`build_workspace_repair_prompt` 生成补做清单。
2. `extensions_page._AgentWorker.run`：主循环 completed 后（非长文工作流）调用验收；不通过先向主模型发一次补做指令（自己用 read/write/run 工具，不再委派子模型）；补做后再次验收，通过才保留 completed；仍不通过把 `stopped_reason` 改成 `incomplete`，`deliverable_detail` 附缺少/未更新/未运行清单，并 emit notice。`all_steps` 汇总主循环、自动补位与补做步骤供脚本运行检查。
3. `chat_page._on_collab_done`：新增 `elif reason == "incomplete"` → 橙色警告“工作区交付检查未通过：<detail>。任务未确认完成（标记 incomplete）…”。不会触发自动导出。
4. 新增 `tests/test_workspace_deliverable_gate.py` 7 项（只更新 data.json 会被拒：README 缺失、summarize.py 未更新/未运行；更新文件 + run ok 才通过；文件写了但脚本未成功运行仍拒；没有点名文件跳过；补做 prompt；worker/chat 接线）；共 **208 项全绿**。

验证：`unittest discover` **208 项全绿**、fake 网关 13/13、`release_gate.py` 2/2 PASS。

## 第十二轮修复（温网女单再试：主模型连续重复同一个 delegate_task → fallback）

现象：硬件/上下文正常（6.3GB、-c 4096、11435）；预搜索 5 条正确；主模型第 1 步委派通用助手复核（子模型返回诺斯科娃/捷克/21岁），第 2 步却用完全相同的参数再次委派 → `repeated_tool_call` → fallback，工作区没写（data.json 还是 02:01 的上一版；summarize.py 1:10 旧文件；无 README）。

1. `extensions/agent/loop.py`：检测到完全相同的已成功工具调用时，不再立刻 `repeated_tool_call`；先追加“系统提醒：不要再次重复调用；信息足够就直接回答，若要写文件/跑脚本就现在用 write_file / run_python_file 直接完成，不要再委派子模型”，最多提醒 2 次，仍重复才停止（final_answer 仍带真实 observation）。原有“卡死模型”测试仍通过（calls=1、reason=repeated_tool_call）。新增 `tests/test_repeated_call_nudge.py` 2 项（提醒后模型能收尾/仍卡死会停）。
2. `extensions_page._AgentWorker.run`：交付验收与“自动补做一次”的触发从仅 `completed` 扩到 `completed` / `fallback`。这样重复委派后已被应用降级成 fallback 的结果，也会进入门禁：点名文件未更新/脚本未运行 → 用“用户原始请求 + 本轮预搜索资料（1600字）+ 缺项清单”让主模型重新用工具补做（直接自己做，不再委派子模型）；补做通过才 completed，仍不通过标 `incomplete`。
3. 更新 `tests/test_workspace_deliverable_gate.py` 的接线断言；新增 2 项 `test_repeated_call_nudge.py`；共 **208 项全绿**。

验证：`unittest discover` **208 项全绿**、fake 网关 13/13、`release_gate.py` 2/2 PASS。
