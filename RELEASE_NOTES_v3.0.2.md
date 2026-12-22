# PerchLM v3.0.2 发布说明（稳定性改造）

基于 v3.0.1 交接包，按《PerchLM 外部 AI 修复任务书 v3.0.1》完成 P0 全部改造与部分 P1：

## 关键变化

- **本轮要求 / 历史 / 长期记忆分层**：新增 `perchlm/core/conversation_state.py`。每轮发送生成只读 `RequestScope` 快照；新主题不继承上一轮字数/格式/主题，只有“重写一篇/上面那个议题/继续上面的讨论”才继承；长期记忆只有用户明确说“记住/长期记住/以后都按这个”才写入，可在对话页“长期记忆”按钮查看/删除，带作用域。
- **长文固定工作流**：新增 `perchlm/core/response_contract.py` 的 `LongformWorkflow` 阶段机（解析需求→资料→提纲/摘要→主模型写作→自检→交付）；长文/报告/PPT 在协作或项目模式下不再走自由工具循环；子模型只做提纲/复核，失败不阻断主模型。每阶段有轨迹、最多重试 1 次、支持取消。
- **模型输出与工具协议硬约束**：`LocalAgentModel` 解析失败时自动“修复重问”最多 1 次；主智能体启用 strict JSON，非协议文本不再伪装 completed；`thought/tool_call` 只提取 `content` 正文；表格化的退出状态包括 error / repeated_tool_call / max_steps / aborted / validation_failed。
- **文件与最终回答验收门**：`generate_document` 生成前验证正文非空、非 JSON/错误文本、主题一致、不含旧主题、字数达标；先写临时文件，用 python-docx / python-pptx 重新打开验证通过后原子改名；文件名带时间戳且不覆盖旧成果；只有 completed 且回答有效才自动生成文件。
- **可观测性（P1 部分）**：新增 `perchlm/core/diagnostics.py`，`_AgentWorker` 记录 start/finish/error 结构化事件到 `~/.perchlm/diagnostics/runs.jsonl`；支持脱敏导出 zip 诊断包（API Key / Bearer / Windows 用户名路径）。
- **搜索词与判别**：清洗后残留的孤立要求词（“要/需要/和”等）从搜索词/主题中剔除；`写一篇关于…的文章，要2000字 word版` 的搜索词稳定为纯主题。
- **合并方补丁（同一 v3.0.2）**：搜索词不再误删“和平/和谐/与自然”里的“和/与/及”；“不超过/以内/左右/大约”等字数上限或约数不再当下限逼模型续写；长文判别区分动词“报告”与要写的报告/周报；正文里解释 `thought`/`tool_call` 字段不再被当成协议输出吞掉。新增 4 项回归测试。

## 验证

- 单元测试：116 项全部通过（基线 84 + 原修复包 28 + 合并补丁 4，见 `tests/test_stability_contract_v301.py`）。
- fake OpenAI 网关验收脚本：`py -3.12 tools/fake_gateway_acceptance.py`，A–I 共 13 项全部 PASS。
- 变更说明详见 `CHANGES_v3.0.2.md`。

## 第三轮补充（同一 v3.0.2，文件已更新）

- **顶部常驻“本轮约束”横幅**：对话页顶部始终显示本轮要求（主题 / 格式 / 字数 / 联网策略 / 是否用历史 / 长期记忆 / 继承主题），带“查看记忆（N）”和“清除本轮约束”按钮；每次发送后刷新。
- **项目模式接上长文阶段机**：勾选“本地项目模式（实验）”后，长文/报告/PPT 仍走固定阶段机（不再被跳过）；阶段机写完正文后把交付文件（.docx / .pptx / .md / .txt，按请求推断）生成到所选工作区，最终回答里带文件路径；不会往 `~/.perchlm/exports` 再重复导出一份。
- **屏幕适配**：窗口不再写死 1320×840，按当前屏幕可用区 0.92 限幅并居中，小屏 / 150% 缩放下关闭、最小化按钮不再跑出屏幕；导航栏可收缩换行；顶部栏拆两行；八个页面统一包滚动区，放不下时可滚到不裁切；对话页选项区按内容申请高度、空间不够时只滚选项区，消息区和输入框保持可见；扩展中心每个 Tab 独立滚动；所有对话框按屏幕限幅并居中。
- **验证**：123 项单元测试全部通过（新增 `tests/test_layout_and_project_longform.py` 7 项）；fake 网关 13/13 PASS；新增离屏 UI 冒烟 `tools/ui_layout_smoke.py`，在 1320×840 / 1256×669 / 838×471 下逐页截图，0 errors。
- 详见 `CHANGES_v3.0.2.md` 第 6 节。

## 第四轮补齐（同一 v3.0.2，文件已更新）

- **协议硬约束（P0-3）**：主智能体请求带 `response_format` json_schema（llama.cpp 编译为 grammar）；不支持的老服务端自动去掉 `response_format` 重试，降级为“提示词协议 + 解析失败修复重问 1 次”。
- **模型预检与能力适配（P1-5）**：真读 GGUF `context_length`、按模型/硬件/用户指定算 prompt 预算与 max_tokens（不再固定 4096/5200）；请求前 endpoint 健康检查给出可读中文；llama.cpp / OpenAI-compatible / Ollama 适配器，Ollama `/api/tags` `/api/show` 列模型与能力；主模型启动失败自动切备用本机模型（不下载）；设置页可填备用模型路径、Ollama 地址并检测。
- **运行时守护（P1-6）**：`RuntimeGuard` 每秒检查，进程意外退出自动重启（最多 3 次，超限 `gave_up`），健康检查连续失败也重启，手动停止不触发；端口占用自动换空闲端口；事件写入 diagnostics。
- **搜索可靠性（P1-7）**：搜索失败重试 1 次、本地缓存（TTL 默认 30 分钟）、URL/标题去重、域名白/黑名单、网页指令注入清洗（build_search_context 与 compact 版）。
- **可观测性（P1-8）**：普通单模型聊天也记录 start / search_decision / search_result / export / finish 事件；`compute_metrics` 统计 7 类指标；扩展中心“更新与平台”新增“一键导出诊断包（脱敏）”按钮。
- **评估门与安全（P2-9 / P2-10）**：新增 35 项测试（共 158 项）、`tools/release_gate.py`、`tools/metrics_report.py`、`.github/workflows/ci.yml`；`security_policy.py` 静态拒绝子进程/网络/eval/删除等危险 Python 调用，子进程只传白名单环境变量，解释器只允许 python/python3/py，搜索支持域名策略。
- **验证**：158 项单元测试全绿；fake 网关 13/13；离屏 UI 冒烟 0 errors；`release_gate.py` 2/2 PASS。详见 `CHANGES_v3.0.2.md` 第 7 节。

## 第五轮修复（同一 v3.0.2，真机试跑暴露的问题）

- **降级直答不再伪装 completed**：工具循环失败、应用改用预搜索资料直接答时，状态标 `fallback`；聊天页显示明确警告“任务未确认完成、未自动生成文件”，诊断如实记录；不再自动导出降级回答。
- **脚本失败先改再跑**：`run_python_file` 退出码非 0 改为失败，并提示“先用 write_file 修改脚本再运行，不要重复运行同一个未修改的脚本”；`run_python_file` 不再被 AgentLoop 自动重试（防止副作用跑两遍）；项目模式提示词提醒不要写跨行单引号 f-string。
- **搜索二次召回**：查询含“赛季 / 年度 / 目前 / 最新”等修饰词时，自动去掉修饰词再搜一次并合并去重；实测 `2026年F1赛季车手总冠军` 现在能召回“安东内利加冕最年轻世界冠军”的片段。
- **复核员提示词加强**：必须核对给定资料/调用工具，找不到证据就写“无法确认”，不能只回“一致”（1.5B 能力有限，`verified` 仍是模型自填）。
- **测试**：新增 `tests/test_failure_recovery_v302.py` 11 项 → 169 项全绿；fake 网关 13/13；`release_gate.py` 2/2 PASS。详见 `CHANGES_v3.0.2.md` 第 8 节。

## 第五轮 UI 修正：聊天区滚动

- **流式回答自动跟随到底**：用户停留在底部时，新 token 到达就跟着往下滚；一旦用户自己往上翻（离底部超过 4px）就暂停跟随，不再被拉回；滚回底部自动恢复。用 `QTimer.singleShot(0)` 等 Qt 更新滚动范围后再贴底，修掉之前 `maximum` 晚一拍导致“停在原地”的问题。
- **打开/切换会话停在最新**：启动加载、切换会话、新建对话、切回对话页、从并排对比切回来，都强制滚到最新一条消息。
- **验证**：新增 `tools/ui_scroll_smoke.py`，离屏 Qt 实测滚动跟随、上翻保留、回底恢复、会话切换贴底全部 PASS。详见 `CHANGES_v3.0.2.md` 第 9 节。

## 第六轮修复：子模型协议文本不再当成功结果

- 温网试跑中 1.5B 子模型返回被截断的协议 JSON（`{"thought":"简短思考","content":"…`），被当成成功结果交给主模型，导致主模型重试同一委派并触发 `repeated_tool_call` → `fallback`，文件没写。
- `subagents.py` 新增 `subagent_deliverable_text()`：完整 JSON 只取 `content` 正文；截断 JSON、只有 thought、只有 tool_call 一律拒绝；`_run_subagent` 收到空正文会返回 `ok=False` 并提示调整委派或改用复核员/资料检索员。
- 新增 `tests/test_subagent_protocol_guard.py` 8 项 → 共 **177 项全绿**；fake 网关 13/13；`release_gate.py` 2/2 PASS。详见 `CHANGES_v3.0.2.md` 第 10 节。
- （第六轮初版曾提醒“改选复核员 / 换空工作区”；第七轮已改成软件自己兜住，见下节。）

## 第七轮修复：不让用户改角色 / 删旧文件，软件自己兜

- **复核员/资料检索员自动带 web_search；通用助手继承全部父工具**：通用助手 tools 保持 `[]`（继承 web_search / write_file / run_python_file 等）；通用助手提示词明确先用 web_search 核对给定资料、结论附依据。
- **子模型改说人话**：非 strict 的 `LocalAgentModel` 提示词改为“信息足够直接自然语言回答，不要 JSON/thought 外壳；只有确实调用工具才输出 JSON”；主智能体 strict JSON 协议不变。
- **失败文案不再让用户换角色**：提示主模型换委派内容或自己完成，不要原样重复同一委派。
- **旧工作区直接复用**：项目模式提示词明确工作区里可能是用户有用旧文件、禁止删除，同名文件可覆盖（覆盖前自动备份到 `.perchlm_backups`），也可先读再改；不再要求新建空文件夹。
- **测试**：新增 `tests/test_collab_roles_autowork.py` 9 项 + `tests/test_search_quality_retry.py` 3 项 → 共 **189 项全绿**；fake 网关 13/13；`release_gate.py` 2/2 PASS。详见 `CHANGES_v3.0.2.md` 第 11、12 节。

## 第八轮修复：预搜索质量兜底 + 恢复通用助手全部工具

- **通用助手恢复继承全部父工具**：上一轮把 `通用助手` 的 tools 塞成 `["web_search"]`，反而限制成只剩搜索、不能写文件/跑脚本。现在 assistant tools 保持 `[]`（继承 web_search / write_file / run_python_file 等）；只有 researcher/reviewer 预置工具才追加 web_search。
- **搜索质量兜底**：查询变体增加去年前缀（2026年美网男单冠军 → 美网男单冠军）；预搜索评估结果质量（相关性过滤命中、条数、相关度），差（fallback / 少于 2 条 / 相关度 <0.34）就等 0.6 秒重试一次取更好的；低相关上下文警告加强为“无关就说未查到，不要用记忆补”；预搜索上下文从 3 条提到 4 条。实测同一份美网预搜索返回 5 条正确结果（兹维列夫夺冠、谢尔顿、3:1），fallback=False。
- **自动备份**：失败那轮 `data.json` 被覆盖成错误内容，原文件已自动备份在 `.perchlm_backups/data.json.20261222_014005_943957.bak`（512 字节）。
- **测试**：新增 `tests/test_search_quality_retry.py` 3 项 → 共 189 项全绿；fake 网关 13/13；`release_gate.py` 2/2 PASS。详见 `CHANGES_v3.0.2.md` 第 12 节。

## 第九轮修复：按实际启动上下文约束智能体预算

- 法网试跑中预搜索正确（5 条、兹维列夫/科博利/3-2），但硬件推荐降到“1B-3B / 512-2048”，模型以 `-c 2048 -ngl 8` 启动（接口 11436）；对话页仍按模型标称 32768 算出 12000 字符智能体提示词 → llama-server HTTP 400 → 工具循环 error → fallback。另发现上一轮强制结束旧 PerchLM 留下孤儿 `llama-server.exe`（占 11435 与显存），已清理。
- `model_capabilities.plan_context_budget` 提示词下限 2500→1200；新增 `resolve_agent_budget(...)` 用实际运行时 context/prompt/max_output 再取小；`LocalAgentModel` 提示词下限 2500→1200，HTTP 400 压缩从 `max(3200, 预算-1500)` 改为 `max(1200, 预算-1500)`。
- `library_page` 启动成功/备用成功时把实际 context/prompt/max_output 记到共享 config（停止/失败清掉），`chat_page`、`extensions_page` 算智能体预算时使用。
- 新增 `tests/test_runtime_budget_bounds.py` 6 项 → 共 **195 项全绿**；fake 网关 13/13；`release_gate.py` 2/2 PASS。详见 `CHANGES_v3.0.2.md` 第 13 节。

## 第十轮修复：启动时自动清理孤儿 llama-server

- 正常关闭不会残留（closeEvent 会 stop 主模型服务，子模型在 worker finally 里 stop；停止生成/切换模型也会停）。**被强制结束**（任务管理器/Stop-Process）时 llama-server 子进程会成孤儿，继续占端口和显存——这是上次 28516 的来源。
- `inference.cleanup_orphan_llama_servers(api_key)`：只清理“进程名 llama-server + 命令行 `--api-key` 与本机 config.api_key 完全一致 + 父进程不是活着的 PerchLM”的真孤儿；terminate 2 秒不退再 kill；不会误杀其它 llama-server 或另一个运行中的 PerchLM 的服务。
- `main_window` 在加载配置后、检测硬件前先调用清理，避免残留把显存/上下文判低。
- 新增 `tests/test_orphan_cleanup.py` 4 项 → 共 **199 项全绿**；fake 网关 13/13；`release_gate.py` 2/2 PASS。详见 `CHANGES_v3.0.2.md` 第 14 节。

## 第十一轮修复：工作区交付验收，不再“只写一半就 completed”

- 温网女单试跑：预搜索正确、data.json 写了正确的诺斯科娃/21/捷克，但 summarize.py 还是旧 F1 文件、README.md 没生成、脚本没跑，界面却 `completed`（实际委派 2 次）。主模型见“信息一致”就直接回最终答案。
- 新增 `workspace_acceptance.py`：提取用户点名的 `data.json / summarize.py / README.md` 等文件；比对本轮前后的 mtime/size/sha1 确认真的创建或更新；`.py` 必须在 steps 里有成功的 `run_python_file`。
- `extensions_page` 在 completed 后验收；不通过自动让主模型补做一次（用工具自己写/跑，不再委派子模型）；补做仍不通过 → `stopped_reason="incomplete"` + `deliverable_detail`；`chat_page` 新增橙色警告“工作区交付检查未通过：缺少…；未成功运行…”，不自动导出。
- 新增 `tests/test_workspace_deliverable_gate.py` 7 项 → 共 **206 项全绿**；fake 网关 13/13；`release_gate.py` 2/2 PASS。详见 `CHANGES_v3.0.2.md` 第 15 节。

## 第十二轮修复：重复工具调用先提醒；fallback 也进入交付验收/补做

- 温网女单再试：主模型第 1 步正常委派子模型，第 2 步用完全相同参数又委派一次 → `repeated_tool_call` → fallback；不是搜索或上下文问题。
- `extensions/agent/loop.py`：重复的已成功工具调用先追加“系统提醒：不要再次重复调用；信息足够就直接回答，要写文件/跑脚本就现在用 write_file / run_python_file 自己完成，不要再委派子模型”，最多提醒 2 次，仍重复才停。
- `extensions_page`：交付验收和自动补做从仅 completed 扩到 completed / fallback；fallback 也检查点名文件与脚本运行，未通过用“原始请求 + 预搜索资料 + 缺项清单”让主模型直接工具补做一次；通过才 completed，仍不行标 incomplete。
- 新增 `tests/test_repeated_call_nudge.py` 2 项 → 共 **208 项全绿**；fake 网关 13/13；`release_gate.py` 2/2 PASS。详见 `CHANGES_v3.0.2.md` 第 16 节。
