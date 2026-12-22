# PerchLM v3.0.2 变更说明（对应《外部 AI 修复任务书 v3.0.1》）

基线：`PerchLM_v3.0.1_source`（84 项测试全绿）。
交付：完整源码 zip（含新增测试与验收脚本）。

## 1. 需求 → 改动文件 → 状态

| 任务书条目 | 改动文件 | 实现 | 状态 |
|---|---|---|---|
| P0-1 本轮要求/历史/长期记忆分层 | `perchlm/core/conversation_state.py`（新增）、`perchlm/ui/pages/chat_page.py` | `TurnConstraints`/`RequestScope`/`LongTermMemoryStore`；每轮发送生成 `RequestScope` 快照；新主题不读旧约束与旧历史；只有“重写一篇/上面那个议题/继续上面的讨论”等追问才继承主题/字数/格式；长期记忆仅用户明确说“记住/长期记住/以后都按这个”才写入 `~/.perchlm/long_term_memory.json`，可查看/新增/删除/清空（有 scope）；对话页状态区显示本轮约束、是否用历史、继承内容；新增“长期记忆”按钮；普通问答以独立系统层注入本轮约束和显式长期记忆，不写回历史消息 | 完成 |
| P0-2 文章/报告/PPT 固定工作流 | `perchlm/core/response_contract.py`（新增 `LongformWorkflow`）、`perchlm/ui/pages/extensions_page.py` | 阶段机 `parse_request → search → outline → write → self_check → deliver`；每阶段有 `StageTrace`（ok/attempts/detail/elapsed_ms），最多重试 1 次，取消事件立即返回 aborted；长文/报告/PPT 在协作/项目模式走阶段机，不再走自由工具循环；子模型固定做提纲或复核，失败只记录 outline/self_check 失败，不阻断主模型；无工具直答也强制提取纯正文 | 完成（协作/项目/长文模式；普通单模型聊天为直接流式回答 + 导出验收门） |
| P0-3 模型输出/工具协议硬约束 | `perchlm/core/tool_agent.py`、`extensions/agent/loop.py`（沿用）、`perchlm/ui/pages/extensions_page.py` | `LocalAgentModel` 解析不到 JSON 时自动“修复重问”最多 1 次；仍失败：主智能体 `strict_json=True` 抛错并由 `AgentLoop` 标记 `stopped_reason=error`，不再把非协议文本当 completed；子智能体保留自然语言回答回退（兼容既有测试）；`thought/tool_call` 只提取 `content`；重复相同工具调用 → `repeated_tool_call`，步数上限 → `max_steps`，取消 → `aborted`，超时/HTTP 400 → `error`；委派每轮上限 3（沿用 `MAX_DELEGATIONS_PER_RUN`） | 完成（未启用 llama.cpp grammar/response_format，按“解析→修复→最多重试 1 次”路径实现） |
| P0-4 最终回答与文件验收门 | `perchlm/core/response_contract.py`、`perchlm/core/document_files.py`、`perchlm/ui/pages/chat_page.py` | `extract_deliverable_text` 只取正文；`validate_final_answer` 校验非空、非 JSON/错误文本、无 `thought/tool_call`/`模型调用失败` 等、主题匹配、不含旧主题、字数按本轮 `RequestScope`；`generate_document` 生成前验收，先写同目录隐藏临时文件，python-docx/python-pptx 重新打开验收通过后 `os.replace` 原子落盘；文件名带时间戳且冲突追加后缀，不覆盖旧文件；自动导出仅 `completed` 且回答有效才执行；字数取 `scope.min_chars` 而不是拼接搜索提示 | 完成 |
| P1-3 搜索与资料可靠性 | `perchlm/core/search_rules.py`、`perchlm/core/conversation_state.py` | 保留并回归多源搜索、结果过滤、显式本地豁免；补充清洗残留要求词（要/需要/不要/关于/和 等）与主题指令碎片过滤（只根据我给的材料/这段话/材料/不要）；新增显式“不要联网/只根据我给的材料”回归测试；**合并方补丁**：只删独立成词的“和/与/及”，不再误删“和平/和谐/与自然”等词首词中字，并清掉“控制在/以内/左右/不超过”等字数要求残留 | 部分（未新增搜索缓存/重试层；沿用既有搜索源与过滤逻辑） |
| P1-4 可观测性与诊断 | `perchlm/core/diagnostics.py`（新增）、`extensions_page.py` | `RunRecorder` 将 start/finish/error 结构化事件追加到 `~/.perchlm/diagnostics/runs.jsonl`（含 run_id、主题、字数、是否使用历史/长期记忆、搜索开关、停止原因、耗时、委派次数）；`export_bundle()` 导出脱敏 zip（Authorization/Bearer、`sk-`、`api_key`、`C:\Users\<name>` 脱敏）；`summarize_events` 统计运行成功率 | 部分（已有事件与导出 API/单元测试，未在界面增加“一键导出诊断包”按钮；普通单模型聊天未记录事件） |
| P1-5 回归测试与评估 | `tests/test_stability_contract_v301.py`（新增 28 项 + 合并补丁 4 项 = 32 项）、`tools/fake_gateway_acceptance.py`（新增） | 全量 116 项测试通过；fake OpenAI 网关脚本覆盖 A–I 共 13 项检查全部 PASS | 完成（真实 1.5B/7B 模型 smoke 因本机无模型权重未执行） |
| P1-6 安全权限边界 | 沿用 `workspace_tools`、既有测试 | 未删除/放宽既有路径逃逸校验；现有 `test_workspace_tools` 继续通过 | 沿用既有实现，未新增改动 |

## 2. 验收用例覆盖（证据）

| 用例 | 覆盖方式 | 结果 |
|---|---|---|
| A 换主题不继承旧要求 | `tools/fake_gateway_acceptance.py`（scope/搜索词/Word 正文校验）+ 单元测试 `test_new_topic_does_not_inherit_old_constraints` | PASS |
| B “重写一篇”继承主题/要求 | 验收脚本 + 单元测试 `test_explicit_follow_up_inherits_topic_and_requirements` | PASS |
| C 长提示词搜索词清洗 | 验收脚本 + 单元测试 `test_search_cleaning_drops_task_instructions_and_leftover_words` | PASS |
| D 润色=本地 | 验收脚本 + 既有 `tests/test_search_policy.py` | PASS |
| E 不要联网=本地 | 验收脚本 + 同上有测试 | PASS |
| F “写论文 生命 1000字”本地 / 研究型写作联网 | 验收脚本 + 既有测试 | PASS |
| G raw JSON tool_call 提取 content 并生成 Word | 验收脚本（fake 网关）+ 单元测试 `TestProtocolExtractionAndValidation`、`TestDocumentAcceptanceGate`、`TestAgentProtocolHardening` | PASS |
| H 重复委派/失败、重复工具、HTTP 400、超时 | 验收脚本 H1–H4（`error`/`repeated_tool_call`/明确超时）+ 既有 `tests/test_extension_integration.py` | PASS |
| I 自动文件内容检查（docx/pptx 可打开、主题正确、无旧主题/思考过程） | 验收脚本 + 单元测试 `TestDocumentAcceptanceGate` | PASS |
| J 全量回归 | `unittest discover` 116 项 OK | PASS |
| K PyInstaller 打包 | 见构建日志与交付说明（`build_pyinstaller_v302.log`、`dist/PerchLM.exe` SHA256） | 见第 4 节 |

## 3. 测试命令与输出摘要

```text
py -3.12 -m unittest discover -s tests
Ran 116 tests in 9.2s
OK
```

> 合并方补丁（同一 v3.0.2 版本号，源码与 exe 均已包含）：外部 AI 原包 112 项全绿，但合并前审查又复现并修了 4 个问题——
> 1. `clean_search_query` 误删词首/词中“和/与/及”（“和平发展”被洗成“平发展”）；现只删独立成词的连词。
> 2. 字数上限/约数被当成下限（“不超过2000字/800字左右/控制在500字以内”被记为 `min_chars`）；现排除上限与约数语境，追问里显式上限也不再继承旧下限，主题不再残留“控制在/以内/左右”。
> 3. 长文判别把动词“报告”当长文（“查天气然后报告给我”误入长文工作流），又漏了“写一份周报/整理成报告”；现按写作/交付语境判断，并识别 500 字以上的明确篇幅目标。
> 4. `extract_deliverable_text` 遇到正文里解释 `"thought"`/`"tool_call"` 字段的普通文字时解析失败返回空串、整段被吞；现保留原文，仅对真正的 JSON/协议输出（含围栏示例）提取正文，仅 thought 的仍拒绝。
> 以上每条都有对应单元测试（新增 4 项，共 116 项全绿），fake 网关验收 13/13 不变。

```text
py -3.12 tools/fake_gateway_acceptance.py
A–I 共 13 项检查
SUMMARY: 13/13 PASS
```

> 注意：本机默认 `python` 是 3.13 且缺少 PySide6/python-docx/python-pptx，请使用 `py -3.12`。

## 4. 构建与 smoke

- 命令：`py -3.12 -m PyInstaller --noconfirm --clean PerchLM.spec`
- 结果：`EXIT=0`，`Build complete!`（日志 `build_pyinstaller_v302.log`）
- 产物：`dist/PerchLM.exe`，115.31 MB
- SHA256：`409d9dbaa2afd32e3b6b2603a186687a47898714ebfc5f46e56687109622d325`
- 隔离启动 smoke：临时 `USERPROFILE`/`APPDATA`/`LOCALAPPDATA` 启动 exe，10 秒后进程仍存活、自动创建 `.perchlm` 数据目录（config/chat_sessions/kb/plugins 等），未生成 `logs/crash.log`；测试后已结束进程。

## 5. 已知限制 / 未完成项

- 未接入 llama.cpp JSON schema / grammar 强约束；采用“提示词协议 + 解析 → 修复重问 1 次 → 明确失败”。
- 长文固定阶段机在“双模型协作”和“本地项目模式”的智能体路径启用（第三轮修复：项目模式不再被跳过，见第 6 节）；普通单模型聊天仍为直接流式回答（生成文件前同样经过验收门）。
- 子模型失败/超时目前记录为阶段失败并继续主模型写作；未实现子模型自动重启/换模型。
- P1-1 模型能力表、自动上下文预算、备用模型切换未实现；仅保留原有 HTTP 400 压缩重试与超时参数。
- P1-2 运行时守护仅沿用既有子进程停止与取消逻辑；无新增端口占用自动重启。
- P1-3 搜索缓存/去重/重排沿用既有实现，未新增外部搜索重试与提示注入硬隔离层。
- P1-4 诊断包导出为 Python API（未加界面按钮）；普通单模型聊天路径未记录结构化事件。
- P1-5 未在本机运行真实 1.5B/7B 模型 smoke（无模型权重）；换模型回归需在具备模型的机器上补跑。
- 第三轮已补离屏 UI 冒烟截图（见第 6 节）；仍未做真人手工 GUI 操作；打包 exe 启动 smoke 见第 4 节。

## 6. 第三轮补充（同一 v3.0.2：补 P0-1 / P0-2 缺口 + 屏幕适配）

| 条目 | 改动文件 | 实现 |
|---|---|---|
| P0-1 顶部常驻“本轮要求”横幅 | `perchlm/ui/pages/chat_page.py` | 对话页中栏最上方新增常驻横幅 `scope_banner`：显示 `RequestScope.describe()` 全文（当前请求 / 主题 / 格式 / 字数 / 联网策略 / 是否用历史 / 引用历史 / 长期记忆 / 继承主题）+ 长期记忆条数；带“查看记忆（N）”“清除本轮约束”两个按钮；每次发送后、`showEvent`、关闭长期记忆窗口后刷新；窄屏自动换行。 |
| P0-2 项目模式接阶段机 | `perchlm/core/response_contract.py`、`perchlm/ui/pages/extensions_page.py`、`perchlm/ui/pages/chat_page.py` | 新增 `should_use_longform(request, workspace_dir)`：工作区不再作为绕过阶段机的理由，`_AgentWorker.run` 改用它。新增 `_AgentWorker._save_longform_to_workspace`：阶段机成功后用 `generate_document` 把正文按推断类型（docx / pptx / md / txt）生成到工作区并走原有验收门，最终回答追加 `【已生成文件】路径`；失败则保留正文并提示。`_on_agent_run` 现在把 `current_request=goal` 传给 worker；项目模式长文已落盘工作区时不再往 `~/.perchlm/exports` 重复导出。 |
| 第 11 条 屏幕适配 | 新增 `perchlm/ui/layout_utils.py`；`main_window.py`、`chat_page.py`、`library_page.py`、`extensions_page.py`、`monitor_page.py`、`market_page.py` | 窗口按光标所在屏可用区 0.92 限幅并居中（`clamp_size` 纯函数 + `fit_window_to_screen`），不再写死 1320×840 把系统标题栏（关闭/最小化）顶出屏幕；最小尺寸随可用区让步。导航栏不再 `setFixedWidth(196)`（150–196 可缩、文字换行）。顶部栏拆两行（标题+按钮 / 高级模式）。主窗口每个页面外包 `QScrollArea`，内容放不下时可滚到，不裁切。对话页选项区单独可滚动（默认 1320×840 下 `v_range=0` 无需滚动；窗口矮时只滚选项区，消息区和输入框始终可见）。对话各控制行拆多行、去掉写死最小宽（240/260/280）；扩展中心每个 Tab 各自包滚动、MCP/智能体工具栏拆行；监控图表最小高 140→110；所有 `dlg.resize(w,h)` 改为 `fit_dialog`（按屏幕限幅并居中父窗口）；长标签/提示 `setWordWrap(True)`。 |
| 回归测试（第三轮） | `tests/test_layout_and_project_longform.py`（新增 7 项）、`tools/ui_layout_smoke.py` | `clamp_size`：1707×1067 / 1920×1080 / 1366×728 / 911×512（150% 小屏）/ 极小屏永不超出可用区；`should_use_longform` 含项目模式；`infer_deliverable_kind`；阶段机在项目模式真实生成 `.docx` 到工作区、不覆盖、最终回答含路径。离屏 UI 冒烟在 1320×840 / 1256×669 / 838×471 下逐页截图并检查滚动范围。 |

第三轮验证结果：

```text
py -3.12 -m unittest discover -s tests   → Ran 123 tests … OK   （116 + 7）
py -3.12 tools/fake_gateway_acceptance.py → SUMMARY: 13/13 PASS
py -3.12 tools/ui_layout_smoke.py <out>   → errors: []（离屏 Qt，逐页截图 24 张）
```

- 1320×840：八个页面外部滚动条 `v_range=0`，对话选项区 `v_range=0`（无多余滚动条）。
- 1256×669（1366×768 @100% 窗口）：页面可完整放下；对话选项区出现内部滚动（`v_range=118`），消息区与输入框仍可见。
- 838×471（模拟 911×512 逻辑可用区 / 1366×768 @150%）：各页、各 Tab 均有滚动条可滚到底；对话页需横向滚动（页面最小宽约 852）；系统标题栏不再被顶出屏幕（窗口高度/位置由可用区限幅）。

## 7. 第四轮补齐（同一 v3.0.2：P0-3 与 P1-5/6/7/8、P2-9/10 全部收口）

上一轮表里标 🟡/🔴 的 7 条，本轮逐条补齐：

| 条目 | 改动文件 | 实现 |
|---|---|---|
| P0-3 协议硬约束 | `perchlm/core/tool_agent.py` | 新增 `AGENT_STEP_RESPONSE_FORMAT`（json_schema：thought / content / tool_call）；主智能体（strict_json）请求带 `response_format`，llama.cpp server 编译成 grammar；老服务端 HTTP 400 提到 response_format/json_schema/grammar 时自动记住并去掉重试，退回“提示词协议 + 解析失败修复重问最多 1 次”。新增 4 项回归测试。 |
| P1-5 模型预检与能力适配 | 新增 `perchlm/core/model_capabilities.py`；`inference.py`、`tool_agent.py`、`chat_page.py`、`extensions_page.py`、`library_page.py`、`settings_page.py`、`config.py` | 真读 GGUF 元数据 `*.context_length` + 家族默认表 → `ModelCapabilities`；`plan_context_budget` 把 context / prompt 字符 / max_tokens 按“模型-硬件-用户”取小自动算（不再固定 4096 / 5200）；`check_endpoint_health`（连接拒绝 / 401 / 503 加载中 / 模型不在列表 → 可读中文）；`EndpointAdapter` / `LlamaCppAdapter` / `OllamaAdapter`（/api/tags、/api/show）/ `make_endpoint_adapter`；`build_fallback_chain` 只选本机真实存在的备用模型；设置页新增备用模型路径、Ollama 地址与“检测 Ollama”；主模型启动失败自动切备用；Ollama 对话接口自动用已安装模型 tag；agent/聊天智能体传 prompt_char_budget / max_output_tokens。 |
| P1-6 运行时守护 | 新增 `perchlm/core/runtime_guard.py`；`inference.py`、`library_page.py`、`config.py` | `RuntimeGuard` 每秒 poll：进程意外退出（非手动 stop）→ 自动重启（默认最多 3 次、1s 退避）→ 超限 `gave_up`；健康检查连续失败也重启；手动停止/切换模型不触发；所有事件写 diagnostics `stage=runtime`；`InferenceLaunchConfig.auto_port` 端口被占用自动换空闲端口，界面更新 API 地址；设置页可配守护开关/最大重启次数。 |
| P1-7 搜索可靠性 | `perchlm/core/websearch.py`、`local_team.py`、`chat_page.py`、`config.py`、`settings_page.py` | `search_web` 增加：失败重试 1 次（0.3s 间隔）、本地 JSON 缓存（TTL 可配，默认 30 分钟，0=关）、URL/标题去重、域名白/黑名单过滤；`sanitize_untrusted_text` 清洗网页里的指令注入语句 / system prompt / `<|im_start|>` 等，build_search_context 与 compact 版本都走清洗。搜索调用点传入配置里的 TTL 与域名名单。 |
| P1-8 可观测性 | `perchlm/core/diagnostics.py`、`chat_page.py`、`extensions_page.py` | 普通单模型聊天也记录结构化事件：start（模型/联网/KB/深度思考/历史/字数/格式/主题）→ search_decision（action/need_search/source/reason/query）→ search_result（结果数/error）→ export（ok/kind/path/error）→ finish（耗时/来源数/停止原因/JSON 泄露/旧主题命中）；`compute_metrics` + `format_metrics_summary` 统计成功率、搜索错误率、旧主题混入率、JSON 泄露率、旧要求继承率、超时率、文件验收失败率；扩展中心“更新与平台”新增“一键导出诊断包（脱敏）”按钮并弹出统计。 |
| P2-9 回归测试与评估门 | 新增 `tests/test_full_completion_v302.py`、`tests/test_model_switch_matrix.py`、`tools/release_gate.py`、`tools/metrics_report.py`、`.github/workflows/ci.yml` | 新增 35 项：协议 response_format/降级、GGUF 上下文/预算、endpoint 健康、Ollama 适配、备用链、RuntimeGuard 重启/放弃/手动停止/健康检查、搜索缓存/重试/去重/域名/注入清洗、诊断指标、安全策略、CI/发布门文件。`tools/release_gate.py` 一条命令跑单测 + fake 网关（可选 `--with-ui`）；`metrics_report.py` 从 runs.jsonl 汇总；CI 在 Windows + Ubuntu / Python 3.12 上 push/PR 自动跑。 |
| P2-10 安全边界 | 新增 `perchlm/core/security_policy.py`；`workspace_tools.py`、`settings_page.py`、`config.py` | `scan_python_source` 拒绝 subprocess / os.system / socket / urllib / requests / ctypes / eval / exec / compile / __import__ / pickle / shutil.rmtree / winreg / 绝对路径 open；`safe_subprocess_env` 只传白名单环境变量（不把 API Key / Token / 代理密码给模型脚本）；`interpreter_allowed` 只允许 python / python3 / py；`build_workspace_tools(..., python_scan=...)` 默认开启（设置可关）；搜索域名白/黑名单；仍保留路径逃逸拒绝、覆盖前备份、MCP 写操作确认。 |

第四轮验证：

```text
py -3.12 -m unittest discover -s tests   → Ran 158 tests … OK   （123 + 35）
py -3.12 tools/fake_gateway_acceptance.py → SUMMARY: 13/13 PASS
py -3.12 tools/ui_layout_smoke.py <out>   → errors: []
py -3.12 tools/release_gate.py            → RELEASE GATE SUMMARY: 2/2 PASS
```

- 残留（如实）：真实 1.5B/7B 模型 smoke 未跑（环境未加载权重）；显存按硬件推荐 + 双载预检，无逐模型精确估算，协作模式无强制 GPU 串行锁；静态 Python 扫描不是 OS 沙箱；极老 llama-server 不认 `response_format` 时降级为提示词协议 + 修复重问。

## 8. 第五轮修复（真机试跑暴露的问题）

用户按测试题实际跑了“双模型协作 + 联网搜索 + 本地项目模式”（Qwen2.5-7B 主模型 + 1.5B 复核员），暴露并修复：

| 问题 | 改动文件 | 实现 |
|---|---|---|
| 工具循环失败后的降级直答被标成 `completed` | `perchlm/ui/pages/extensions_page.py`、`perchlm/ui/pages/chat_page.py` | 新增 `_fallback_agent_result(...)`：工具循环没有正常收尾、应用改用预搜索资料直接整理回答时，`stopped_reason="fallback"`（不再伪装 completed）。聊天页新增 fallback 警告：“任务未确认完成，本轮未自动生成文件，请检查工作区文件”；诊断 finish 如实记 `fallback`；自动导出只在 `completed` 时发生，所以不会再悄悄导出降级回答。 |
| 脚本 `exit_code != 0` 仍返回 `ok=True`，主模型重复运行同一报错脚本 | `perchlm/core/workspace_tools.py`、`perchlm/core/tool_agent.py`、`perchlm/ui/pages/chat_page.py` | `run_python_file` 非零退出改为 `ok=False`，错误文本含 `exit_code`、stderr 与“[提示] 先用 write_file 修改脚本再运行；不要重复运行同一个未修改的脚本”；`AgentLoop` 的 `no_retry_tools` 加入 `run_python_file`（脚本可能有副作用，不能自动重跑两遍）；项目模式提示词加“不要用跨行单引号 f-string（会 SyntaxError）；报错先 write_file 修改再重跑”。 |
| “赛季/年度”等修饰词让搜索拿不到核心事实（`2026年F1赛季车手总冠军` 只返回薪资榜+揭幕战） | `perchlm/core/local_team.py` | 新增 `expanded_search_queries`（原查询 + 去掉“本赛季/赛季/年度/今年/目前/最新”后的查询）与 `search_web_expanded`（两次搜索合并去重，任一成功即可）；`run_agent_presearch` 与 `web_search` 工具都走它。实测去掉“赛季”后能召回“20岁68天，史上最年轻F1年度总冠军…Kimi Antonelli…墨西哥站…加冕2026赛季”的片段。 |
| 复核员只回“一致”，主模型把 `verified` 写 true | `perchlm/core/local_team.py` | 复核员提示词加强：必须先看本轮搜索资料/调用工具核对，找不到支持证据就明确说“无法确认”，不得只回“一致”。（1.5B 复核员能力有限，`verified` 字段仍由模型自填，应用不做自动盖章。） |

第五轮验证：

```text
py -3.12 -m unittest discover -s tests   → Ran 169 tests … OK   （158 + 11）
py -3.12 tools/fake_gateway_acceptance.py → SUMMARY: 13/13 PASS
py -3.12 tools/release_gate.py            → RELEASE GATE SUMMARY: 2/2 PASS
真实搜索自检（run_agent_presearch）       → 预搜索 3 条里包含 Kimi Antonelli 加冕年度总冠军的片段
```

## 9. 第五轮 UI 修正：聊天区自动跟随到底 + 打开停在最新消息

| 要求 | 改动文件 | 实现 |
|---|---|---|
| 流式生成时聊天区跟着往下走，除非用户自己往上翻 | `perchlm/ui/pages/chat_page.py` | 新增粘底状态 `_chat_stick_bottom` 与滚动条 `valueChanged` 监听：用户在底部（离底部 ≤4px）时，每个 token 追加和整页重绘都滚动到底；用户滚轮/拖动上翻后状态置 False，后续渲染保留原位置、不再拉回；滚回底部自动恢复。内容增长后 Qt 的滚动范围会“晚一拍”更新，新增 `_schedule_chat_scroll_to_bottom()` 用 `QTimer.singleShot(0)` 在下一轮事件循环再贴底（旧代码立刻 `setValue(maximum)` 拿到旧最大值，所以经常停在原地）。发送新消息时强制恢复跟随。 |
| 每次打开对话 / 切换会话停在最新一条 | `perchlm/ui/pages/chat_page.py` | `showEvent`（打开对话页）、从“双模型并排对比”切回单对话、`_load_sessions`（启动加载）、`_on_session_selected`（切换会话）、`_create_new_session`（新建对话）都调用 `_scroll_chat_to_latest()` 或先置粘底再渲染。 |
| 验证 | `tools/ui_scroll_smoke.py`（新增） | 离屏 Qt 脚本：初始在底部；追加 token 跟随；手动上翻后新增不拉回；滚回底部恢复；切换会话 / 重新显示停在最新。结果 `scroll smoke: PASS`。 |

## 10. 第六轮修复（温网试跑：子模型把协议 JSON 当回答）

温网测试里主模型委派“通用助手（1.5B）”复核，子模型把**被截断的协议 JSON** 原文当回答交回：
`{"thought":"简短思考","content":"依据2026年温网男单冠军、…`。它被当成成功结果交给主模型，主模型又原样重试同一个 `delegate_task` → `repeated_tool_call` → `fallback`，工作区文件没有写（当时 `fallback` 标记和警告已正常显示）。

| 问题 | 改动文件 | 实现 |
|---|---|---|
| 子模型（strict_json=False）的协议 JSON / 截断 JSON 被当成功结果 | `perchlm/core/subagents.py` | 新增 `subagent_deliverable_text(text)`：子模型最终文本是 JSON 对象或 JSON 代码围栏时，用 `extract_deliverable_text` 只取 `content` 正式正文；截断 JSON、只有 `thought`、只有 `tool_call` → 返回空串。`_run_subagent` 用它清洗 `answer`；为空时返回 `ok=False`，错误提示“子智能体返回未完成 JSON/工具协议文本，请调整委派内容或改用复核员/资料检索员”，不再把协议垃圾当成功结果交给主模型。 |
| 回归测试 | `tests/test_subagent_protocol_guard.py`（新增 8 项） | 完整 JSON 只取 content、截断 JSON 拒绝、只有 thought 拒绝、tool_call 拒绝、自然语言保留、正文里提到 thought 不误杀、fenced JSON 提取、源码确实调用守卫。 |

验证：`unittest discover` **177 项全绿**、fake 网关 13/13、`release_gate.py` 2/2 PASS。

> （本节初版曾建议“改选复核员/资料检索员、换空工作区”；用户指出发布软件不该让用户承担这些，已在第 11 节改成软件自己解决。）

## 11. 第七轮修复：角色与旧工作区由软件兜住，不要求用户改设置/删文件

| 问题 | 改动文件 | 实现 |
|---|---|---|
| 复核员/资料检索员缺 web_search（通用助手靠继承全部父工具，第八轮修正） | `perchlm/core/local_team.py` | `make_simple_subagent` 在预置工具非空（researcher / reviewer）且本轮开启联网时追加 `web_search`；通用助手 tools 保持 `[]` → 继承全部父工具（`web_search`、`write_file`、`run_python_file` 等都在）；通用助手提示词明确“需要外部事实时先用 web_search 核对给定资料或自行检索；给出结论附依据”。 |
| 1.5B 子模型被“只输出 JSON”提示逼出协议 JSON（还常截断） | `perchlm/core/tool_agent.py` | `LocalAgentModel` 非 strict（子智能体）提示词改为“信息足够时直接用自然语言回答，不要 JSON/thought 外壳；只有确实需要调用工具时才输出 JSON”；无工具时 `_tool_prompt` 也提示自然语言。主智能体 strict 的 JSON 协议保持不变。 |
| 失败文案让用户换角色 | `perchlm/core/subagents.py` | 协议文本被拒时提示“请换一种更具体的委派任务，或由主模型直接完成；不要原样重复同一个委派”，不再要求用户改选角色。 |
| 建议换空工作区（用户的旧文件有用） | `perchlm/ui/pages/chat_page.py` | 项目模式提示词明确：工作区里可能已有用户的旧文件，不要删除；同名文件可直接覆盖（程序覆盖前自动备份到 `.perchlm_backups`），也可先 `read_file` 查看再改。同一工作区可继续复用。 |
| 回归测试 | `tests/test_collab_roles_autowork.py`（新增 9 项） | 通用助手 tools 保持空=继承全部父工具、研究员/复核员带 web_search、非 strict 提示自然语言、strict 保持 JSON、无工具 tool_prompt、失败文案不要求换角色、项目提示复用旧文件。 |

验证：`unittest discover` **189 项全绿**、fake 网关 13/13、`release_gate.py` 2/2 PASS。

## 13. 第九轮修复（法网试跑：实际启动上下文 2048，却仍按模型标称 32768 给 12000 字预算）

现象：预搜索正常，返回 5 条法网正确结果（兹维列夫、科博利、3-2），但工具循环第一步就 `error`，应用用预搜索资料 fallback 出正确摘要；子模型委派 0 次。诊断：硬件推荐成了“1B-3B / 安全上下文 512-2048”，模型以 `-c 2048 -ngl 8` 启动、接口变成 `11436`；而对话页按 GGUF 标称上下文（32768）算出的智能体提示词预算是 12000 字符 → llama-server HTTP 400 → 工具循环 error。

根因两部分：① 上一轮强制结束旧 PerchLM 进程留下孤儿 `llama-server.exe`（PID 28516，`-c 4096 -ngl 20`，占着 11435 和约 3GB 显存），新进程只能用 11436、硬件推荐降到 2048 —— 已手动结束该孤儿进程；② 软件自己的问题：聊天页/扩展页算智能体预算时只按模型标称上下文，没有用模型库**实际启动**的 context / prompt / max_output 预算。

| 问题 | 改动文件 | 实现 |
|---|---|---|
| 小上下文（-c 2048）仍按 32768 给 12000 字提示词 | `perchlm/core/model_capabilities.py` | `plan_context_budget` 提示词下限 2500→1200（2048 上下文下算得 2304 字，不再抬到 2500）；新增 `resolve_agent_budget(caps, runtime_context_size, runtime_prompt_budget, runtime_max_output_tokens)` 把实际运行上限再取小。 |
| 400 压缩反而放大提示词 | `perchlm/core/tool_agent.py` | `LocalAgentModel.max_prompt_chars` 下限 2500→1200；HTTP 400 压缩从 `max(3200, 预算-1500)` 改为 `max(1200, 预算-1500)`。 |
| 运行时预算没有传给对话页/扩展页 | `perchlm/ui/pages/library_page.py`、`chat_page.py`、`extensions_page.py` | 启动成功 / 备用模型成功时 `_remember_runtime_budget(cfg)` 把实际 context/prompt/max_output 记到共享 config；停止 / 启动失败清掉；对话页与扩展页用 `resolve_agent_budget(..., runtime_*)` 取小。 |
| 回归测试 | `tests/test_runtime_budget_bounds.py`（新增 6 项） | 2048 上下文预算 ≤2500、运行期上限取小、模型接受 2304 字符预算、library 记住/清空预算、对话页/扩展页读取 runtime 预算、400 压缩不再放大。 |

验证：`unittest discover` **195 项全绿**、fake 网关 13/13、`release_gate.py` 2/2 PASS。孤儿 llama-server 已清理，端口 11435 / 显存已释放。

## 14. 第十轮修复：启动时自动清理孤儿 llama-server（强制退出留的尾巴）

正常关闭（`closeEvent → scheduler.stop()/extensions_page.shutdown_agent()/chat_page.shutdown_arena()`）不会残留：子模型在 `_AgentWorker.run` 的 finally 里 `server.stop()`，主模型在 closeEvent 里 `scheduler.stop()`。**但程序被强制结束（任务管理器 / Stop-Process）时，PyInstaller 拉起的 llama-server 子进程会成为孤儿**，继续占端口和显存（之前的 28516 就是这么来的，导致只能用 11436 且显存/上下文被误判降低）。

| 改动 | 实现 |
|---|---|
| `perchlm/core/inference.py` | 新增 `cleanup_orphan_llama_servers(api_key)`：筛选 进程名含 `llama-server` + 命令行 `--api-key` 与本机 `config.api_key` 完全一致 + 父进程不是活着的 PerchLM（真孤儿）；先 terminate，wait_procs 2 秒不退再 kill；返回被结束的 PID。不会误杀用户自己启动的其它 llama-server，也不会碰另一个运行中的 PerchLM 的模型服务。 |
| `perchlm/ui/main_window.py` | 在 `self.config = AppConfig.load()` 之后、`self.detector = HardwareDetector()` 之前调用清理——先清孤儿再检测硬件，避免残留进程把显存/上下文判低。 |
| `tests/test_orphan_cleanup.py`（新增 4 项） | 只清本机 api_key 的孤儿、活 PerchLM 的子进程不动、其它 key / 非 llama 进程不动、空 key 不调用 process_iter、terminate 失败会 kill、main_window 的调用在硬件检测前。 |

验证：`unittest discover` **199 项全绿**、fake 网关 13/13、`release_gate.py` 2/2 PASS。

## 15. 第十一轮修复（温网女单试跑：只写对 data.json 却标 completed）

现象：预搜索 5 条正确（诺斯科娃/21岁/捷克/2-1 穆霍娃），共委派 2 次，`data.json` 02:01:33 已写入正确值（champion 诺斯科娃、age 21、country 捷克）；但 `summarize.py` 还是 1:10 的旧 F1 文件、`README.md` 不存在、脚本没运行，界面却 `completed`。主模型第 3 步又委派子模型“复核”，第 4 步见信息一致就直接回最终答案，没有做 summarize.py/README/run，程序也没有验收 —— 假 completed。

| 改动 | 实现 |
|---|---|
| 新增 `perchlm/core/workspace_acceptance.py` | `requested_workspace_files(request)` 提取用户点名的文件（data.json / summarize.py / README.md 等）；`snapshot_workspace_files` 记录本轮开始前的 mtime/size/sha1；`evaluate_workspace_deliverables(workspace, request, before, steps)` 检查：每个点名文件存在且本轮指纹变化（创建或更新）、点名的 `.py` 在本轮 steps 中有 `run_python_file` 且 `ok=True`；`build_workspace_repair_prompt` 生成补做清单。 |
| `perchlm/ui/pages/extensions_page.py` | 主循环 completed 后（非长文工作流）调用验收；不通过先向主模型发一次补做指令（自己用 read/write/run 工具，不再委派子模型）；补做后再次验收，通过才保留 completed；仍不通过把 `stopped_reason` 改成 `incomplete`，`deliverable_detail` 附缺少/未更新/未运行清单，并 emit notice。`all_steps` 汇总主循环、自动补位与补做步骤供脚本运行检查。 |
| `perchlm/ui/pages/chat_page.py` | 新增 `elif reason == "incomplete"` → 橙色警告“工作区交付检查未通过：<detail>。任务未确认完成（标记 incomplete）…”。不会触发自动导出。 |
| 回归测试 | 新增 `tests/test_workspace_deliverable_gate.py` 7 项（只更新 data.json 会被拒：README 缺失、summarize.py 未更新/未运行；更新文件 + run ok 才通过；文件写了但脚本未成功运行仍拒；没有点名文件跳过；补做 prompt；worker/chat 接线）；共 **206 项全绿**。 |

验证：`unittest discover` **206 项全绿**、fake 网关 13/13、`release_gate.py` 2/2 PASS。

## 16. 第十二轮修复（温网女单再试：主模型连续重复同一 delegate_task → fallback）

现象：硬件/上下文正常（6.3GB、-c 4096、11435）；预搜索 5 条正确；主模型第 1 步委派通用助手复核（子模型返回诺斯科娃/捷克/21岁），第 2 步却用完全相同参数再次委派 → `repeated_tool_call` → fallback，工作区没写（data.json 还是 02:01 上一版、summarize.py 1:10 旧文件、无 README）。

1. `extensions/agent/loop.py`：重复已成功调用不再立刻结束；追加“系统提醒：不要再次重复调用；信息足够就直接回答，若要写文件/跑脚本就现在用 write_file / run_python_file 直接完成，不要再委派子模型”，最多提醒 2 次，仍重复才 `repeated_tool_call`（final_answer 仍带真实 observation）。新增 `tests/test_repeated_call_nudge.py` 2 项：提醒后模型能收尾（completed，calls=1）、仍卡死会停。
2. `extensions_page._AgentWorker.run`：交付验收/自动补做触发从仅 `completed` 扩到 `completed` / `fallback`；fallback 结果也会进入门禁：点名文件未更新/脚本没运行 → 用“用户原始请求 + 本轮预搜索资料（1600字）+ 缺项清单”让主模型重新自己用工具补做；补做通过才 `completed`，仍不通过标 `incomplete`。
3. 更新 `tests/test_workspace_deliverable_gate.py` 接线断言；共 **208 项全绿**。

验证：`unittest discover` **208 项全绿**、fake 网关 13/13、`release_gate.py` 2/2 PASS。

## 12. 第八轮修复（美网试跑：预搜索只回 1 条泛结果 + 通用助手被改窄）

现象：预搜索只返回 1 条“2026年_百度百科”（搜索源抽风）；1.5B 通用助手凭记忆编出“德约科维奇/纳达尔”，主模型据此写了错误 `data.json`；随后主模型把“写 summarize.py 并运行”委派给通用助手，但上一轮给通用助手塞了 `tools=["web_search"]`，反而把它限制成只剩搜索、不能写/跑文件 → 重复委派 → fallback。

| 问题 | 改动文件 | 实现 |
|---|---|---|
| 通用助手被上一轮改窄成只有 web_search，不能写文件/跑脚本 | `perchlm/core/local_team.py` | `make_simple_subagent` 恢复 `if include_web_search and tools and ...`：reviewer/researcher 追加 `web_search`；assistant tools 保持 `[]` → `SubagentManager` 继承全部父工具（web_search、write_file、run_python_file 等），能真正写项目文件、跑脚本。 |
| 搜索源偶尔只返回“2026年节假日/2026年百度百科”这类泛结果仍被当依据 | `perchlm/core/local_team.py`、`perchlm/core/websearch.py` | `expanded_search_queries` 增加“去年前缀”变体（2026年美网男单冠军 → 美网男单冠军）；`run_agent_presearch` 评估结果质量（是否通过相关性过滤、条数、相关度），差（fallback / 少于 2 条 / 相关度 <0.34）就等 0.6s 重试一次，取两次质量更好的那组；低相关上下文警告加强为“无关就说未查到，不要用记忆补”；预搜索给模型的上下文从 3 条提到 4 条（第 4 条常才是“3:1 夺冠”这类关键结果）。 |
| 回归测试 | `tests/test_search_quality_retry.py`（新增 3 项）、更新 `tests/test_failure_recovery_v302.py`、`tests/test_collab_roles_autowork.py` | 坏→好自动重试采用好结果、好→不重试、全坏低相关警告；查询变体包含去掉年份的降级词；通用助手 tools 为空继承全部父工具。 |

实测：同一份美网预搜索修复后返回 5 条相关结果（兹维列夫夺冠、谢尔顿、3:1），`fallback=False`、`attempts=1`。

失败那轮把 `data.json` 覆盖成了错误内容，程序已自动备份到 `.perchlm_backups/data.json.20261222_014005_943957.bak`（512 字节的旧版还在，旧文件没丢）。

验证：`unittest discover` **189 项全绿**、fake 网关 13/13、`release_gate.py` 2/2 PASS。
