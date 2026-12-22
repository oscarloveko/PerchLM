# 架构说明、变更日志与验证状态

## 1. 扩展模块如何合并进主程序

七模块 zip 原本只有独立包、测试和文档，没有界面，也没有接入主程序。本次合并增加了以下粘合层：

- `perchlm/core/extension_center.py`：统一宿主服务，负责调用 `extensions.*` 的路径、知识库、插件、MCP、平台适配和更新器；沿用现有 `~/.perchlm` 便携目录。
- `perchlm/core/tool_agent.py`：把本地模型（文本 JSON 规划协议）、知识库、插件工具与只读 MCP 工具接到 `extensions.agent.loop.AgentLoop`。
- `perchlm/ui/pages/extensions_page.py`：新增“扩展中心”，包含知识库/RAG、插件、MCP、智能体、更新与平台五个标签页；主窗口导航增加入口，关闭时停止 MCP 子进程。
- `perchlm/ui/pages/chat_page.py`：增加“本地知识库”开关；问答时把检索片段附加到用户问题，来源编号与联网结果顺延，回答判定为使用资料后显示来源气泡。闲聊/澄清类动作不注入知识库。
- `mcp_server.py` + `run.py`：同一个 `PerchLM.exe` 通过 `--mcp-server` 参数进入 stdio MCP Server 模式，暴露 `kb_search` 与 `chat`。主程序 exe 保持**窗口子系统**，双击启动桌面界面不会创建控制台；MCP 客户端通过管道启动时窗口 EXE 的 stdin/stdout 仍可用，因此不再需要第二个 exe。
- `PerchLM.spec`：把 `extensions`、`plugins_examples`、`docs` 与 `pypdf` 打入主程序；`requirements.txt` 增加 `pypdf>=5.0.0`。

## 2. 七大扩展模块现状

- **公共治理层 (`extensions/common.py`)**：开关、降级标识、标准错误码与结构化日志；补充智能体重复调用错误码。
- **多平台适配层 (`extensions/platform_adapter/`)**：Windows/macOS/Linux 路径解析、CUDA/Metal/CPU 建议、子进程组回收与沙箱提示。主程序当前固定沿用便携目录；该层不使主程序自动变成三平台可发布产品。
- **知识库/RAG (`extensions/kb/`)**：导入 txt/md/html/docx/pdf、400 字/50 字重叠切块、SQLite、SHA256 增量跳过、BM25 降级检索、来源注记。PDF 需要 `pypdf`；无文本时提示 OCR。内置未加载 embedding 模型，因此检索固定为 BM25 降级；RRF 混合路径保留待接入。
- **MCP 与智能体 (`extensions/mcp/`, `extensions/agent/`)**：stdio/简化 HTTP JSON-RPC 客户端、服务端、风险分级与审计；智能体步数上限、中止、重试、截断、模型错误处理、重复调用检测。服务端 `tools/call` 返回标准 `content` 文本块，并提供 `annotations`。
- **插件生态 (`extensions/plugins/`)**：manifest/API 版本/入口路径校验、ZIP 安全解压、启用状态持久化、故障自动禁用、示例计算器。权限检查只约束宿主注入的 `ctx` API，**不是 Python 代码级沙箱**。
- **自动更新与签名分发 (`extensions/updater/`, `release/`)**：静态清单、SHA256 + 演示级 HMAC、流式下载、备份替换、失败回滚、断网静默跳过；三平台签名脚本仅为脚本骨架。运行中的 Windows 单文件 exe 无法由自身覆盖，主程序只提供检查/下载/校验到指定位置，独立自更新进程尚未实现。
- **验证/分发限制**：主程序交付仍是 Windows 单文件 exe；macOS/Linux 的打包、公证、GPG 分发以及 Windows Authenticode 签名均未在真实发布环境验证。

## 3. 本次验证与修复记录

原始 zip 的自带测试在本机 Windows / Python 3.12 上首次运行失败 2 项：

- **真实缺陷**：`SqliteKnowledgeStore` 的 SQLite 连接没有显式关闭，Windows 下临时目录清理时触发 `PermissionError`。已改为上下文管理器在成功/异常路径都关闭连接。
- **测试自身的平台断言**：macOS 路径断言用正斜杠匹配 Windows 反斜杠路径。代码路径正确，已改为统一分隔符后再断言。

在此基础上补充了以下安全/健壮性修复：

- MCP 子进程：Windows 隐藏控制台、丢弃未读取的 stderr 防止管道写满阻塞、读取线程 + 超时、正确关闭管道、连接失败清理进程、注册表替换前关闭旧客户端；工具无风险标注时默认高风险，支持 MCP `annotations`。
- 插件：校验 ID/入口/权限/API 版本、拒绝 Zip Slip 与越界、允许状态文件、启用前不执行代码、恢复启用状态、重新安装时清掉旧启用记录；计算器限制表达式长度、指数与结果范围，输入错误不崩溃禁用。
- 智能体：模型异常/格式错误返回错误结果而非抛出；重复相同工具调用时停止循环并展示真实结果；插件工具调用不再因用户输入错误直接禁用插件（示例插件自行捕获）。
- 更新器：限制 http/https、流式写盘、2GB 上限、首次安装失败清理半成品、无旧版本时回滚不再假报成功。
- 平台适配：显式传入 `home_override` 时不再读取真实 APPDATA/XDG；隐藏 `nvidia-smi` 与子进程控制台。
- 智能体真实模型探针：使用本地 Qwen2.5-1.5B-Instruct 跑通了两条手动端到端链路——计算器工具得到 `(12+8)*3 = 60.0`，知识库工具找到测试源中的“蓝鲸七号”。这是手动验证，不属于自动化测试，也不能保证所有小模型都稳定遵循 JSON 协议。
- 发布加固：本地 API Key 由静态默认值改为每机随机生成并持久化；未捕获异常写入 `~/.perchlm/logs/crash.log`；首次启动增加一次上手指引；随包附带 `licenses/` 第三方许可证与声明；更新页、MCP HTTP、智能体、插件风险以及 GPU/macOS/Linux 未验证状态在 UI/文档中明示；requirements 去掉未使用的 httpx/nvidia-ml-py，只保留 PySide6、psutil、pypdf、PyInstaller。
- 对话可靠性：每次请求把本机当前日期时间（含时区）和联网开关状态写入用户消息末尾，解决模型凭训练数据报 2023 年旧日期；旧默认系统提示的“简洁”约束迁移为新提示，用户自定义提示不改；流式正文改用隐藏定位符 + QTextCursor 增量追加，不再每个 token 整页 setHtml；思考阶段不逐 token 重绘。
- 联网真实性：显式联网开关开启后，事实性问题强制检索（不再只靠模型分类器）；追问结合上一句用户问题构造检索词；“联网结果不足时按自己的知识回答”的旧提示词已删除，改为结果不足必须说没找到、不得用训练记忆补年份/校长/人物身份；检索来源始终显示，模型未采用或未确认引用时给出警告。搜索源为 360/百度/Bing RSS 抓取 + 可选 SearXNG，反爬或索引缺失时会返回“未找到可靠信息”而不是编造。
- 检索计划：新增 `perchlm/core/search_plan.py`，把问题解析为意图、主语、属性、时间、检索词和备选词的结构化对象（确定性规则，不额外调用模型）；天气、人物/机构介绍、成立时间、职务、价格、赛事、新闻分别走槽位抽取；追问只延续上一条用户问题的主语；代码/翻译/写作/元问题由规则 veto 分类器的误检索；搜索结果先经过主语+意图关键词相关性过滤，泛百科/城市页不进入上下文。`tests/test_search_planning.py` 覆盖天气错字、追问主语、非检索任务和无关结果过滤。
- 同名去重与纠错：搜索上下文要求先按职业/年龄/账号/作品等合并同一对象，只有具体事实冲突才列同名对象；用户纠正上一轮回答时，回答模板和独立思考提示都要求先接受纠正并合并旧条目，避免把同一主播的两个平台页面说成两个人。
- AI 产品事实：ChatGPT/GPT（OpenAI）、Claude（Anthropic）、Gemini（Google）、通义千问/Qwen（阿里云）、文心一言（百度）、豆包（字节跳动）、DeepSeek（深度求索）、Kimi（月之暗面）、Llama（Meta）等产品归属会同时用于强制检索和运行时事实对照；“你跟 ChatGPT 谁强”“你俩谁强”这类对比/追问也会强制检索，避免出现 ChatGPT 由 Anthropic 开发的混淆。
- 联网模式路由：联网开关开启后默认检索，只有 SearchPlan 明确标记为本地任务（问候、元问题、代码、翻译、写作、数学、日期）或分类器高置信度闲聊/吐槽才跳过；模型 need_search 不再能否决未知事实；用户反馈过“需要联网”的相同问题优先强制检索。SearchPlan 新增 `local_only` 字段，数学/日期意图加入本地豁免。
- 推理统计：`_SseChatWorker` 从最后一条 SSE chunk 的 `timings` 读取 `cache_n`、`prompt_n`、`predicted_n`、`predicted_per_second`（缺失时退回 `usage` 与耗时估算），保存到 `ChatMessage.metrics`；对话输入区新增“本轮推理”行，每条助手消息底部显示 `缓存命中 X%（cache/total） · 生成 Y tok/s`；“实时资源监控”页接收精确生成速度并显示最近一轮缓存命中。
- 硬件后端标签：新增 `probe_llama_devices` 解析 `llama-server --list-devices`，`adapt_card_to_runtime_backend` 用实际设备把推荐卡里的 CUDA/ROCm/DirectML 替换为 Vulkan/CPU 等真实可用后端，并将 `backend_priority` 收敛为 `llama.cpp <实际后端>`。当前包实测设备为 Vulkan0（RTX 5070）和 Vulkan1（Intel），因此不再显示 llama.cpp CUDA。
- 视觉模型配套：Qwen2-VL 内置模型增加 mmproj 伴生下载元数据（同仓库 f16，SHA256，HF 镜像/官方站备用）；模型市场下载时自动把主 GGUF 与 mmproj 加入同一队列，主模型已存在时只补下缺失的 mmproj；模型库扫描忽略 mmproj，不当作独立模型。存在 mmproj 时 llama-server 自动追加 `--mmproj`；mmproj 下载完成后重启模型服务即可用图片，启动配置比较也包含 mmproj 路径。
- 文件上传与后端健壮性：对话页按钮统一为“上传文件”菜单，文本/代码/PDF 可直接转为上下文，图片仅在视觉模型并存在同目录 `mmproj*.gguf` 时启用，音频/视频灰显并提示；非视觉模型发送消息时 `build_openai_messages(is_vision_model=False)`，历史图片不再重发，杜绝图片请求 HTTP 500 后所有后续消息连环失败。推理后端启动前改为检查可执行文件 `is_file()`，空 custom 后端直接提示；`subprocess.Popen` 异常转为错误列表，不再未捕获崩溃；模型库下拉框禁用未安装/未配置的 vLLM/Ollama/custom 选项并显示提示。识别到视觉模型和 mmproj 时会自动向 llama-server 追加 `--mmproj`。`mmproj` 文件不会被模型库当作独立模型展示。
- 下载源加固：10 个内置模型补齐 SHA256；9 个魔搭主源模型回退到 HF 镜像（Qwen2.5-7B 也切到魔搭），Qwen2-VL-7B 走 hf-mirror 并回退到 Hugging Face 官方站；联网搜索结果也记录另一侧 HF 地址。多源下载前各读取 512KB GGUF 文件头并测速，选更快的渠道；下载器按 proxy 对应源重试，所选源失败后切换备用源并重新做 SHA256 校验；旧 market_cache.json 加载时自动用当前内置元数据刷新。长文写作指令同步放宽（用户明确要求长文/论文/代码时不受“简洁”限制）。

## 4. 自动化测试范围

当前执行 `python -m unittest discover -s tests -v` 共 **229 项通过**（基线 84 项 + v3.0.2 原修复包 28 项 + 合并方补丁 4 项 + 第三轮 7 项 + 第四轮 35 项 + 第五轮 11 项 + 第六轮 8 项 + 第七轮 9 项 + 第八轮 3 项 + 第九轮 6 项 + 第十轮 4 项 + 第十一轮 7 项 + 第十二轮 2 项 + v3.1.0 21 项）：

- 原有主程序测试 18 项（硬件、下载、搜索解析、SSE、会话等）。
- 原 zip 扩展测试 6 项（RAG 三类文件、MCP stdio、Agent 多步、路径/CPU、更新器、插件权限/隔离）。
- 本次合并/加固新增测试 60 项：
  - `tests/test_extension_integration.py`（14 项）：
    - 知识库：txt 导入/增量/SHA、检索上下文编号、对话注入辅助、空白 PDF 的 OCR 提示、带文本 PDF 与 HTML 导入；
    - 插件：非法 ID 与 Zip Slip 拒绝、状态持久化、签名摘要拦截、计算器边界与不崩溃；
    - MCP/Agent：未知工具默认高风险、未确认拒绝高风险调用、智能体只暴露只读 MCP 工具、模型失败返回、重复调用保护、本地协议 JSON 解析/非 JSON 兜底；
    - 更新器：首次安装失败清理、新文件 SHA 不匹配时保留旧文件。
  - `tests/test_release_hardening.py`（8 项）：旧静态 API key 自动轮换并持久化、自定义 key 保留；未捕获异常写入 crash.log；长文请求指令不被“简洁”规则压制；运行时日期/联网开关注入；旧默认系统提示迁移到新版本；流式隐藏定位符增量追加保持正文/换行；旧数据目录迁移并改写 JSON 路径；llama-server timings 缓存命中与 tokens/s 解析（含 usage 兜底）。
  - `tests/test_download_mirrors.py`（5 项）：内置模型 SHA256/备用源完整性、Qwen2-VL mmproj 伴生元数据、旧市场缓存自动升级、多源测速选快、主源失败后切换备用源并完成 SHA256 校验。
  - `tests/test_perchlm.py` 新增 1 项：联网开关事实性查询强制检索、追问检索词上下文拼接、严格来源提示词禁止退回模型记忆。原有 18 项继续通过。
  - `tests/test_search_planning.py`（6 项）：天气错字规范化、人物/学校检索词、成立时间追问主语延续、AI 产品归属/对比强制检索与事实对照、代码/翻译/写作/数学/日期本地豁免、无关结果过滤。
  - `tests/test_perchlm.py` 新增 4 项：空 custom 后端在 `Popen` 前被拒绝、视觉能力必须同时满足视觉模型名和 mmproj、文本附件读取、llama 设备解析与推荐卡后端标签替换。
  - `tests/test_document_files.py`（3 项）：Word `.docx` 标题/要点/来源生成、PPT `.pptx` 按 Markdown 标题分页（封面 + 3 内容页、要点文本存在）、无标题纯段落回退/默认标题/空内容拒绝/Markdown/TXT 导出。
  - `tests/test_workspace_tools.py`（2 项）：工作区读写/列目录/路径逃逸拒绝；写入并运行 Python 脚本（stdout/exit_code）、生成 `.pptx`（页数）与 `.docx`。
  - `tests/test_search_policy.py`（5 项，含上下文范围用例）：扩展的在线类别（天气/演出/交通时刻/政策/医药/价格/金融/体育/旅游/教育等）、本地豁免（问候/元问题/代码/翻译/算术/日期/纯诗/润色/明确不联网/根据上文）、研究型写作覆盖与搜索词清洗、任务词清理回归。
  - `tests/test_subagents.py`（12 项）：子智能体默认配置/保存/损坏文件容错、委派参数与每轮 3 次上限/停止、真实 HTTP 兼容接口流程、子智能体工具排除 `delegate_task` 且无启用项时不添加委派、失败工具步骤后仍可完成、主智能体停止向运行中的子智能体传播、简单角色预设与 agents 临时覆盖、自动子模型服务使用空闲端口/CPU/2048 上下文并可停止、智能体检索判别（天气规范化/本地豁免）与 web_search 工具注入、搜索网页摘录抓取（本地 HTTP 测试页真实提取天气预报）。

**已做的隔离启动测试**：用临时 `USERPROFILE`（空数据目录）且 PATH 仅含 System32/Windows（不含 Python）启动打包 exe：出现“欢迎使用 PerchLM（栖木）”对话框和主窗口 `PerchLM（栖木）— 本地模型工作台`，自动创建 config/key/知识库/插件目录，`.welcome_shown` 正确生成；同环境下 `--mcp-server` 的 `tools/list` 返回 `kb_search` 与 `chat`。这验证了打包 exe 不依赖本机 Python 和旧配置，但不是完整的干净 Windows 10/11 虚拟机安装测试。

**未自动化/待验证**：Windows 真机上的完整用户流程、真正干净的 Windows 10/11 安装镜像、macOS/Linux 实机与打包签名、Windows 证书签名与 SmartScreen、CUDA/Metal 实机、bge embedding、真实 HTTP MCP 服务端/会话、完整 agent 在多种模型上的稳定性、第三方 MCP 客户端对 `PerchLM.exe --mcp-server` 的兼容性、独立自更新进程。国内源真机测速和“联网模型库”接入魔搭搜索尚未完成；当前魔搭是内置模型源，搜索仍走 Hugging Face 镜像。主程序 UI 没有 GUI 自动化测试套件。

## 5. 依赖与许可证

| 模块/组件 | 依赖库 | 许可证 | 说明 |
| :--- | :--- | :--- | :--- |
| 核心扩展框架 | Python 3.11+ 标准库（`sqlite3`/`zipfile`/`ast`/`hashlib`/`hmac`/`urllib`） | PSF-2.0 | 零强制第三方依赖即可运行 |
| Python 解释器 | Python 3.12.10（打包内置） | PSF-2.0 | 许可证见 `licenses/Python-LICENSE.txt` |
| 打包器 | PyInstaller 6.22.3 | GPL-2.0-or-later + bootloader 例外 | 见 `licenses/PyInstaller-COPYING.txt` |
| PDF 解析 | `pypdf` | BSD-3-Clause | 已加入 requirements 与打包依赖；无文本时提示 OCR |
| 桌面 UI 宿主 | `PySide6` / `shiboken6` / Qt 6.12.1 | LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only OR commercial | 见 `licenses/README.md`；公开分发需满足 LGPL 替换/重链接要求 |
| 硬件监控 | `psutil` | BSD-3-Clause | 主程序系统与显存采集 |
| 本地推理后端 | llama.cpp build 13435 | MIT | 随 `vendor/` 分发；见 `licenses/llama.cpp-LICENSE.txt` |
| 开发依赖 | `httpx` / `nvidia-ml-py` | 已移除 | 当前源码未使用，已从 requirements/启动脚本删除 |

**许可证说明**：`licenses/` 目前收录了上述主要组件的许可证文本，但 Qt 自带第三方组件（libpng、freetype、zlib 等）的逐项声明尚未收全；公开分发前需按 `licenses/README.md` 补齐。PySide6/Qt 的 LGPL-3.0 义务不会因为免费分发而消失，单文件 exe 无法直接替换内置 Qt 库时尤其需要通过公开源码/构建脚本提供重链接能力。

## 6. CHANGELOG

### v3.0.2-context-layering-longform-workflow-acceptance（2026-12-21）
- 新增 `perchlm/core/conversation_state.py`：`TurnConstraints` / `RequestScope` / `LongTermMemoryStore`。`build_request_scope()` 每轮生成只读快照；只有明确追问（“重写一篇/上面那个议题/继续上面的讨论”）才读取最近历史并继承主题与必要要求；新主题复位本轮约束；长期记忆只在用户明确“记住/长期记住/以后都按这个”时写入，文件 `~/.perchlm/long_term_memory.json`，可查看/删除并带 `scope`（global/session/project）。
- `chat_page.py`：`_on_send_collab` / `_on_send` 发送前调用 `build_request_scope`，把 `request_scope` 传给 `_AgentWorker`；状态栏/提示展示 `scope.describe()`（本轮约束、是否使用历史、长期记忆条数）；工具条新增“长期记忆”管理按钮；普通问答通过独立系统层注入本轮约束与显式长期记忆，不把内存写回历史消息；自动导出与手动生成文件前统一走验收门，仅 `completed` 且正文有效才生成。
- 新增 `perchlm/core/response_contract.py`：`extract_deliverable_text()` 只从 JSON 的 `tool_call.arguments.content` / `content` 提取正文，拒绝仅 thought/tool_call；`validate_final_answer()` / `validate_generated_file()` 校验非空、协议泄露、错误文本、主题一致、不含旧主题、字数按本轮要求；`LongformWorkflow` 固定阶段机（parse_request→search→outline→write→self_check→deliver），每阶段有轨迹、最多重试 1 次、取消事件，写作失败/字数不足/旧主题混入均不得 completed。
- `extensions_page.py`：`_AgentWorker` 接受 `request_scope`；长文/报告/PPT 走 `_run_longform_workflow`，子模型固定负责提纲或复核，失败不阻断主模型；`_plain_model_answer` 使用正文提取；失败/超时/重复调用保持明确 `stopped_reason`，不伪装 completed；记录结构化运行事件。
- `perchlm/core/tool_agent.py`：`LocalAgentModel` 非 JSON 输出时自动“修复重问”最多 1 次；`build_agent_loop` 主智能体启用 `strict_json=True`，非协议文本返回 error 而非 completed。
- `perchlm/core/document_files.py`：`generate_document` 增加 `expected_topic` / `forbidden_topics` / `min_chars` 参数；生成前验收，先写隐藏临时文件，用 python-docx/python-pptx 重新打开验收后 `os.replace` 原子落盘，时间戳+后缀避免覆盖。
- 新增 `perchlm/core/diagnostics.py`：`RunRecorder` 追加 JSONL 运行事件（阶段、停止原因、耗时、是否使用历史/长期记忆、主题、字数、委派次数）；`export_bundle()` 导出脱敏 zip（Authorization/Bearer/sk-/Windows 用户目录）。
- 搜索词清洗：`search_rules.clean_search_query` 清掉清洗后残留的孤立要求词（“要/需要/不要/关于/和”等），`conversation_state._extract_topic` 过滤“只根据我给的材料/这段话/材料/不要”等指令碎片，避免把指令当作主题或搜索词。
- 版本号更新为 3.0.2（`perchlm/core/config.py`、`perchlm/__init__.py`、入门指南）。
- 测试：新增 `tests/test_stability_contract_v301.py` 28 项，全量 112 项通过；新增 `tools/fake_gateway_acceptance.py` 用本地 fake OpenAI 网关覆盖验收用例 A–I（13 项 PASS）。
- **合并方补丁（同一 v3.0.2，已打入 exe）**：`search_rules.clean_search_query` 只删独立成词的“和/与/及”，不再把“和平发展/和谐社会/与自然和谐相处”洗坏，并清掉“控制在/以内/左右/不超过”等字数残留；`conversation_state.extract_turn_constraints` 把“不超过/以内/左右/大约”等上限或约数排除出 `min_chars`，追问里显式上限不再继承旧下限；`response_contract.is_longform_request` 区分动词“报告”（“查天气然后报告给我”不再误入长文）与要写的报告/周报，并识别 500 字以上的明确篇幅目标；`extract_deliverable_text` 对正文里解释 `"thought"`/`"tool_call"` 字段的普通文字保留原文（不再吞成空串），仅对真正的 JSON/协议输出提取正文，仅 thought 的仍拒绝。新增 4 项回归测试，全量 116 项通过，fake 网关验收 13/13 不变。
- **第三轮补充（同一 v3.0.2，已打入 exe）**：① 对话页顶部新增常驻 `scope_banner`，显示 `RequestScope.describe()` 全文、长期记忆条数与“查看记忆 / 清除本轮约束”按钮（每次发送后刷新）；② 项目模式不再绕过长文阶段机（`should_use_longform`），阶段机成功后由 `_save_longform_to_workspace` 按 `infer_deliverable_kind` 把正文生成 `.docx/.pptx/.md/.txt` 到工作区并追加 `【已生成文件】路径`，不再重复导出到 exports；③ 新增 `perchlm/ui/layout_utils.py`：`clamp_size` / `fit_window_to_screen` / `fit_dialog` / `make_scrollable`，窗口按可用区 0.92 限幅居中、导航 150–196 可缩换行、顶部栏两行、八个页面外包滚动区、对话选项区按内容申请高度可独立滚动、扩展各 Tab 独立滚动、监控图表最小高 140→110、所有对话框 `fit_dialog`。新增 `tests/test_layout_and_project_longform.py` 7 项（123 项全绿）与 `tools/ui_layout_smoke.py` 离屏 UI 冒烟（1320×840 / 1256×669 / 838×471，0 errors）。
- **第四轮补齐（同一 v3.0.2，已打入 exe）**：① `tool_agent.py` 主智能体带 `response_format` json_schema，老服务端不支持时自动降级；② 新增 `model_capabilities.py`（GGUF `context_length`、`ModelCapabilities`、`plan_context_budget`、`check_endpoint_health`、`EndpointAdapter`/`OllamaAdapter`、`build_fallback_chain`），`inference.apply_hardware_recommendation` 用能力预算替代固定 4096/5200，聊天/智能体传 prompt 与 max_tokens 预算，设置页新增备用模型 / Ollama 地址检测，主模型启动失败切备用；③ 新增 `runtime_guard.py`：进程意外退出/健康检查失败自动重启（默认 3 次，超限 gave_up），手动停止不触发，端口占用自动换空闲端口（`auto_port`）；④ `websearch.py` 增加缓存（TTL）、重试 1 次、去重、域名白/黑名单与 `sanitize_untrusted_text` 注入清洗；⑤ 普通聊天接入 `RunRecorder`（start / search_decision / search_result / export / finish），`diagnostics.compute_metrics` 输出 7 项指标，扩展中心新增“一键导出诊断包（脱敏）”按钮；⑥ 新增 `security_policy.py`（Python 静态安全扫描、子进程环境白名单、解释器白名单）、`build_workspace_tools(python_scan=True)`；⑦ 新增 35 项测试（共 158 项）、`tools/release_gate.py`、`tools/metrics_report.py`、`.github/workflows/ci.yml`。
- **第五轮修复（真机试跑暴露，同一 v3.0.2，已打入 exe）**：① 工具循环失败后的降级直答 `stopped_reason="fallback"`（不再伪装 `completed`），聊天页新增 fallback 警告，自动导出不再触发；② `run_python_file` 非零退出改 `ok=False` 并提示“先用 write_file 修改脚本再运行”，`AgentLoop` 对 `run_python_file` 不自动重试，项目提示词提醒别写跨行单引号 f-string；③ `local_team.expanded_search_queries` / `search_web_expanded`：查询含“赛季 / 年度 / 目前 / 最新”等修饰词时去掉后再搜一次并合并去重，预搜索与 `web_search` 工具都走它；④ 复核员提示词要求核对资料/调用工具，无证据就说“无法确认”；⑤ 新增 `tests/test_failure_recovery_v302.py` 11 项（共 169 项）。
- **第六轮修复（温网试跑，同一 v3.0.2，已打入 exe）**：子模型（strict_json=False）把被截断的协议 JSON 当回答交回，被 `_run_subagent` 当成功结果 → 主模型重复委派 → `repeated_tool_call` → `fallback`。`subagents.py` 新增 `subagent_deliverable_text()`：完整 JSON 只取 `content`；截断 JSON / 只有 thought / 只有 tool_call → 空串并在 `_run_subagent` 返回 `ok=False`（提示调整委派或改用复核员/资料检索员）。新增 `tests/test_subagent_protocol_guard.py` 8 项（共 177 项）。另外：`通用助手` 无 web_search 工具，复核请选复核员/资料检索员。
- **第七轮修复（角色/旧工作区由软件兜住，同一 v3.0.2，已打入 exe）**：① `make_simple_subagent` 给 researcher/reviewer 追加 `web_search`；`通用助手` tools 保持 `[]`（继承全部父工具，含 web_search/write_file/run_python_file）；② `LocalAgentModel` 非 strict（子智能体）提示词改为自然语言优先，只有调用工具才输出 JSON，主智能体 strict 不变；③ `_run_subagent` 失败文案不再要求用户换角色；④ 项目模式提示词允许复用用户旧工作区：不要删除旧文件，同名文件可覆盖（覆盖前自动备份到 `.perchlm_backups`），也可先 read_file 再改；⑤ 新增 `tests/test_collab_roles_autowork.py` 9 项。
- **第八轮修复（美网试跑，同一 v3.0.2，已打入 exe）**：① 恢复 `通用助手` tools=[] 继承全部父工具（上一轮误塞成 ["web_search"]，导致它不能写/跑文件）；② `expanded_search_queries` 增加去年前缀变体（如“美网男单冠军”）；`run_agent_presearch` 对结果做质量评分（过滤命中/条数/相关度），差就等 0.6s 重试一次取更好的；低相关上下文警告加强为“无关就说未查到，不要用记忆补”；预搜索上下文 3 → 4 条；③ 新增 `tests/test_search_quality_retry.py` 3 项（共 189 项）。实测美网预搜索恢复 5 条正确结果（兹维列夫/谢尔顿/3:1）。
- **第九轮修复（法网试跑，同一 v3.0.2，已打入 exe）**：硬件推荐降到 1B-3B / 512-2048，模型 `-c 2048 -ngl 8` 启动，但对话页按模型标称 32768 算 12000 字符提示词 → HTTP 400 → 工具循环 error → fallback。① `plan_context_budget` 提示词下限 2500→1200，新增 `resolve_agent_budget(caps, runtime_*)`；② `LocalAgentModel` 下限 2500→1200，400 压缩从 `max(3200, 预算-1500)` 改 `max(1200, 预算-1500)`；③ `library_page` 启动/备用成功时 `_remember_runtime_budget(cfg)` 写共享 config（停止/失败清掉），`chat_page`、`extensions_page` 按 runtime 预算取小；④ 新增 `tests/test_runtime_budget_bounds.py` 6 项（共 195 项）。另清理上一轮强杀 PerchLM 留下的孤儿 llama-server（28516，占 11435 与显存）。
- **第十轮修复（启动清理孤儿 llama-server，同一 v3.0.2，已打入 exe）**：正常关闭不会残留；强制结束 PerchLM 时 llama-server 子进程会成孤儿占端口/显存。`inference.cleanup_orphan_llama_servers(api_key)` 只清“进程名 llama-server + `--api-key` 等于本机 config.api_key + 父进程不是活着的 PerchLM”的孤儿（先 terminate，2 秒不退再 kill）；`main_window` 在 `AppConfig.load()` 后、`HardwareDetector()` 前调用；新增 `tests/test_orphan_cleanup.py` 4 项（共 199 项）。
- **第十一轮修复（工作区交付验收，同一 v3.0.2，已打入 exe）**：新增 `workspace_acceptance.py`（提取点名文件、快照、验收：点名文件必须本轮创建/更新且指纹变化，`.py` 必须有成功 `run_python_file` step）；`extensions_page` completed 后验收，不通过让主模型自行补做一次（不委派子模型），仍不通过改 `stopped_reason="incomplete"` 并附 `deliverable_detail`；`chat_page` 新增 incomplete 橙色警告且不自动导出；新增 `tests/test_workspace_deliverable_gate.py` 7 项（共 206 项）。
- **第十二轮修复（重复调用提醒 + fallback 也验收，同一 v3.0.2，已打入 exe）**：`extensions/agent/loop.py` 重复已成功调用先追加系统提醒（不要再重复；直接回答或 write_file/run_python_file 自己完成），最多 2 次再停；`extensions_page` 交付验收/自动补做触发从仅 completed 扩到 completed/fallback，fallback 也带预搜索资料让主模型补做；新增 `tests/test_repeated_call_nudge.py` 2 项（共 208 项）。
- **第五轮 UI 修正（聊天区滚动）**：`chat_page.py` 增加粘底状态 `_chat_stick_bottom` 与滚动条 `valueChanged` 监听：在底部时流式追加/整页重绘跟随到底；用户上翻后暂停、回底恢复；`QTimer.singleShot(0)` 等 Qt 更新滚动范围后再贴底（修掉 maximum 晚一拍的“停在原地”）；`showEvent`、`_switch_mode` 切回、`_load_sessions`、`_on_session_selected`、`_create_new_session` 强制滚到最新；新增 `tools/ui_scroll_smoke.py` 离屏验证（PASS）。

### v3.0.1-context-scope-new-topic（2026-12-21）
- 新增 `search_rules.CONTEXT_REFERENCE_RE` 与 `context_needs_previous(query)`：有“重写/继续/上面那个/按照上面”等引用词，且当前句自身清洗后主题长度 ≤8 字时才视为跟进；换新问题（没有引用词）不带上文。
- `chat_page._on_send_collab`：history_lines 仅在跟进时读取最近 4 条；search_hint 仅在跟进时附加最近用户消息（最多 2 条）。新问题只搜当前主题。
- `_AgentWorker` 新增 `current_request`（默认 search_query/goal）；`_requested_min_chars` 改用 current_request，不再从拼接了旧消息的 search_query 继承“2000字”。
- ChatPage 传 current_request：跟进时用 search_hint，新问题时只用当前 query_text。
- 验收：seed 上一轮用户“外星信号2000字word版”+ 助手上一轮文章；当前“总结一下北京演唱会的情况 做成word” → 预搜索“北京演唱会”5条；主模型 prompt 无“外星信号/2000字”；最终回答无旧内容；docx 标题“北京演唱会总结”，doc_chars 1051，不含“外星信号/2000字”，含北京演唱会内容。
- `tests/test_search_policy.py` 新增 `test_new_topic_does_not_inherit_previous_requirements`，总测试 84。

### v3.0.0-search-rules-library-expansion（2026-12-21）
- 新增 `perchlm/core/search_rules.py`：`TASK_FILLER_WORDS`（200+ 任务/协作/格式/长度词 + 正则约束）、`clean_search_query`、`ONLINE_CUE_GROUPS`（weather/events/schedules/prices/finance/sports/news/policy/health/travel/education/people_org/tech_product/general_reference/factual_question 共 15 类、300+ 词）、`LOCAL_CUE_PATTERNS`（greeting/meta/code/translation/math/date/pure_writing/rewrite）、`WRITING_RE`/`WRITING_RESEARCH_CUES`、`EXPLICIT_LOCAL_RE`/`EXPLICIT_SEARCH_RE`、`analyze_search_need` dataclass.
- `local_team.clean_agent_search_query` 改委托 `search_rules.clean_search_query`（共享规则，去重代码）。补“收集/搜集/最新/并/查资料/写上面/自由分工/观点/支持”等后，截图输入 clean = “人类是否应该回应外星信号”。
- `search_plan`：`_detect_intent` 新增 `rewrite`；把 writing 检测移到 intro 前，并允许写与文章之间跨 60 字；`_REWRITE_RE` 优先于天气（“润色…今天天气很好”不再被识别天气）。`plan_search` 调 `analyze_search_need`：研究型写作（文章/论文/报告 + 观点/议题/论证/资料/证据/不少于…）need_search=True/local_only=False 且 search_query 用清洗后的主题；other/how_to 命中在线类别时联网；明确“不联网/只根据我给的材料”优先本地。`looks_like_factual_query` 改用同一决策（仍保留旧 regex 兜底）。
- 新增 `tests/test_search_policy.py` 4 项；更新原有用例断言。总测试 83。回归：普通“写一篇论文 生命 1000字”仍本地；Explicit local 如“只根据我给的材料总结一下，不要联网”即使包含“联网”也本地；在线类别回归见测试列表。

### v2.9.4-query-delivery-json-extract（2026-12-21）
- `clean_agent_search_query` stopwords 补齐“写一篇/足够了/再交付/交付/足够/确保/保证/达标/还要/检查”等；单独出现的“要”字用 `(?<!\S)要(?!\S)` 去掉。截图输入现在 clean/agent query = “人类是否应该回应外星信号”。
- `_AgentWorker._extract_text_from_model_json`：在 `_plain_model_answer` 返回时解析模型可能输出的 JSON；优先取 tool_call.arguments.content（兼容 arguments 为 JSON 字符串），其次取 content；不把 thought 当正文。Emergency 直答 prompt 明确“不要输出 JSON、thought 或 tool_call”。
- Emergency 仅在提取后的 plain_answer 不是 `_looks_like_bad_final` 时替换结果；续写片段也拒绝 bad final。
- ChatPage `_looks_like_agent_failure` 扩展识别原始 JSON (`"tool_call"/"thought"/"content"`) 与“模型重复调用…”；`_on_collab_done` 对 completed 但最终回答 JSON 时设 warning，`_auto_export_message`/手动生成都会拒绝把 JSON 排版成文件。
- 验收（截图同款提示词）：搜索“人类是否应该回应外星信号” 3 条相关的网易/搜狐结果；fake 主模型第一轮返回残缺 JSON → 应用无工具直答 → fake plain 返回 JSON make_document tool_call → 提取 arguments.content → 最终正文正确、Word 420 字、标题正确、无 thought/tool_call；400=0，max system prompt=4032；79项测试通过。
- 明确边界：聊天中的工具过程（含“思考：”）仍可见；最终回答/Word/PPT 正文只取 content，不含思考过程/JSON/工具参数。

### v2.9.3-writing-search-submodel-context-longform（2026-12-21）
- `plan_agent_search`：对 `local_only && intent=="writing"` 且含文章/作文/论文/报告/综述/观点/议题/论证/资料/证据/不少于 等长文请求，不跳过联网；查询用清理后的主题词（combined hint 为“人类是否应该回应外星信号”）。
- Chat `_on_send_collab` 新增 `search_hint`：由当前 query + 最近两条用户消息组成（不含助手工具日志），传给 `_AgentWorker.search_query`。解决“写上面我给出的那个议题”丢失前文主题。
- `clean_agent_search_query` 扩充任务词（我要的/不是这种/必须/支持/检查以后/你们两个/自由分工/写上面/我给出的/那个议题/观点/一篇文章/文章/作文/论文/综述/不少于 等），并移除 `\d+字`；剩余长度 >40 时取最长片段作为主题。新增测试断言。
- `_AgentWorker` 将 `pre["context"]` 通过 `make_simple_subagent(search_context=...)` 注入子模型 system prompt（≤1800 字）；验收中真实 1.5B 子模型能返回相关内容。
- Chat goal 对文章/作文/论文/综述类协作追加分工要求：子模型查资料/列提纲/复核，主模型写最终文章，不重复让子模型写全文。
- `_AgentWorker` 新增 `_looks_like_bad_final`（原始 JSON tool_call、模型错误文本）与 `_requested_min_chars`（不少于/至少 N 字）；即使 `stopped_reason=completed`，回答无效或字数不足且有预搜索资料时也执行无工具直答兜底。
- `_plain_model_answer` 支持 max_tokens；长文初稿用 2560，随后若低于要求最多继续 2 次（每次 ≤1536 token）直至接近 N 字；验收 plain_calls=3，生成长文 docx。
- 文件自动识别 docx 加入 文章/作文/论文/综述。
- 验收3：fake 主模型连续两次重复 delegate（repeated_tool_call）→ 真实 1.5B 带上下文返回 → 无工具直答（初稿+续写）→ docx 标题“人类是否应该回应外星信号”；预搜索 query=“人类是否应该回应外星信号” 3 条；未跳过联网；400=0；max system prompt 4645；79 项测试通过。注意验收 fake 续写文本本身较短，最终字数取决于真实模型输出与续写轮数，程序保证会请求续写到上限轮次，不保证任何模型都稳定达到 2000 字。

### v2.9.2-query-clean-subcontext-toolrecovery（2026-12-21）
- `clean_agent_search_query` 改为任务/协作/格式停用词表（子模型/主模型/查东西/然后/你们自己分工/总结/报告/word/ppt/情况/信息 等，任意位置删），并清掉开头的单字动词；截图2“总结北京演唱会信息 子模型查东西 主模型总结 然后”现在 query=“北京演唱会”；实际 presearch 返回大麦等 5 条相关结果。单测保持通过。
- `make_simple_subagent(..., search_context=...)` 把预搜索结果（最多 1800 字）注入子模型 system prompt；`_AgentWorker` 传入 `pre["context"]`。验收中 1.5B 子模型已输出反光镜/老歌不烧心等真实北京演唱会时间票价。
- `_AgentWorker` 在 `stopped_reason in {error,repeated_tool_call,max_steps}` 且 pre 有结果时，用 `_plain_model_answer`（无工具、一次直接 HTTP completion）整理预搜索资料，替换坏结果并 notice“工具循环没有正常收尾…应用已用预搜索资料直接整理最终回答”；随后仍可按原逻辑自动调度/主模型整合。
- 自动生成文件的候选 title 不再用占位会话名“新对话/默认对话”，让 document_files 用回答第一行标题。
- `_on_collab_done`：仅 completed 才自动生成文件；非 completed 设置明确 warning。错误文本防生成继续保留。
- 验收2：fake 主模型连续两次委派同一 delegate（触发 repeated_tool_call）→ 真实 1.5B 子模型收到预搜索上下文并返回票价/时间 → 应用无工具直答整理成最终北京演唱会报告 → 自动 Word 生成（16 段）；fake 网关 400=0，max system=4683；最终标题从“默认对话”改为回答标题。共79项测试。

### v2.9.1-context-budget-400-fix（2026-12-21）
- 根因：v2.9.0 让主模型调用 web_search 后，把完整搜索上下文（~数千字）+ 工具定义 + 目标 + 历史一起送入，超过 4096 n_ctx，llama-server 返回 HTTP 400；`AgentLoop.run` 把错误作为 final_answer 返回，自动文件又把错误文本排成 Word（标题“默认对话”，正文“模型调用失败…”）。
- 修复 1：`build_compact_search_context` 用于 `run_agent_presearch` 与 `make_web_search_handler`（最多 3 条、摘要 280 字）；预搜索结果仍带低相关提示。
- 修复 2：`_AgentWorker` 预搜索后包装 web_search handler：相同/高度相近 query 返回 57 字提示“已预搜索，不要重复调用”，不再重复加入大上下文。
- 修复 3：`_AgentWorker` max_observation_chars 从 6000/2000 降为 2000/1500；`_on_send_collab` 历史从最近 6 条×1200 字降为最近 4 条×400 字。
- 修复 4：`LocalAgentModel` 新增 max_prompt_chars=5200，`_build_model_messages` 超预算时保留首条用户请求与最近消息、裁中间内容；`__call__` 捕获 HTTPError 400 自动用 3700 字预算重试一次；仍失败抛 RuntimeError 说明缩短后仍失败。
- 修复 5：`_looks_like_agent_failure` 检测“模型调用失败/HTTP 400/模型返回格式错误/智能体模块已关闭”；`_auto_export_message` 和手动 `_generate_file_from_message` 都拒绝把错误文本排版成文件；`_on_collab_done` 失败时设置明确 warning 不再自动生成文件。
- 验收：使用 fake 主模型（网关在 prompt>5200 字时强制 HTTP 400）+ 真实 Qwen2.5-1.5B 子模型 + project+collab+web+自动 Word：主模型先调用 web_search（被短上下文处理），第二轮返回完整报告，主模型 0 次主动委派 → 应用自动调度子模型 → 主模型整合 → 自动 `.docx` 可读；fake 网关 rejected400=0，最大系统 prompt 4497 字符，生成 docx 16 段。
- 新增 `test_agent_prompt_is_trimmed_to_context_budget`，共 79 项。

### v2.9.0-search-provider-collab-fallback-autofile（2026-12-21）
- 搜索源增加 **头条搜索**（`parse_toutiao_html` + 解析 `/search/jump?...&url=` 的真实目标、嵌套 `h5_url`；过滤图片聚合页），并把 search_web 改为多源尝试 + 相关性门槛（`search_relevance_score` 二字词片打分）：SearXNG → 头条 → 360 → 百度 → Bing；达到 0.5 即用，否则存候选最终取最高分。解决 360/百度反爬、Bing 返回征兵/会计泛结果导致“搜到无关内容”。
- `clean_agent_search_query` 再加固：删除“给我做一个word版总结 你们自己分工”尾部、去掉“情况/信息/资料”泛后缀、规范“全国 …”；截图目标现在搜索词是“全国 演唱会”（之前是“全国的 演唱会情况 给我”），实际返回票务平台/本地宝/腾讯演唱会结果。
- `_AgentWorker` 增加 **应用自动调度子模型补位**：用户启用双模型但主模型本轮委派 0 次且正常结束时，应用直接调用子模型（角色 reviewer 则复核主回答；其他角色独立完成子任务），发出 notice 事件，随后再用同一主模型做一轮整合（把子模型结果与前 3 条搜索资料放入 synth prompt）。子模型自动启动/停止仍有效；UI 会显示“应用自动调度…”。
- “文件输出”默认改为 `auto`：`_resolve_file_kind` + `_infer_file_kind_from_text` 按文本自动识别 Word (docx)/PPT(pptx)，“自动识别（说 Word / PPT 就生成）”为首个选项，另保留“只显示文字”。解决“给我做一个word版总结”但文件输出默认只显示文字→不生成 Word 的预期落差；首次报告自动保存到 `~/.perchlm/exports` 并弹出打开。
- 修复 chat_page 漏 import re 导致自动识别 NameError；重新验收：真实搜索修复后返回 5 条相关演唱会结果；手工程序（fake 主模型不调用任何工具 + 真实 Qwen2.5-1.5B 子模型 + 项目模式 + 双模型 + web 搜索）验证：应用自动调度子模型 → 子模型返回 → 主模型整合 → 自动生成 .docx（16 段可读，0 警告）。新增头条解析/相关性测试，共 78 项。

### v2.8.0-guide-and-search-fixes（2026-12-21）
- 修复聊天内双模型协作/项目模式的搜索词污染：`_AgentWorker` 新增 `search_query`，`_on_send_collab` 只传当前用户输入 `query_text` 给预搜索；`goal` 里仍保留精简后的最近历史（跳过 `🫧` 占位、协作气泡只取最终回答）。搜索词清理新增 `clean_agent_search_query`：去掉“收集/做一个报表/做一个关于……的PPT”等任务指令；`plan_agent_search` 只在清理结果更短时替换。
- 修复“搜索返回结果但全被过滤掉”：`run_agent_presearch` 先 enrich 再 filter；filter 全空回退前 3 条并在上下文前加“相关性可能较低”；单模型 `_on_web_search_done` 与双模型对比 `_on_arena_search_done` 同样回退；不把这类情况标成搜索失败。
- 对话内项目模式 + 双模型协作：两个复选框可同时开启；goal 增加“必须实际调用 delegate_task 至少一次”的协作要求；项目 hint 说明可以和协作同时开。项目模式仅在工作区读写、覆盖备份、运行工作区 .py。
- 新增 `perchlm/ui/pages/guide_page.py`：左侧导航 + 顶部“入门指南”按钮；两个页签“简明版：小白快速上手”（4 步开始、任务→页面表、5 个坑）和“详细版：每个功能的作用”（模型市场/模型库/对话/双模型对比/协作/联网/知识库/文件输出/项目模式/量化/监控/扩展中心/设置/限制）。首次欢迎文案改为指向入门指南。
- 测试仍为 77 项（在智能体检索测试里补充了查询清理断言）。

### v2.7.0-local-project-mode（2026-12-21）
- 新增 `perchlm/core/workspace_tools.py`：`list_workspace`、`read_file`、`write_file`（覆盖前备份到 `.perchlm_backups`）、`run_python_file`（受限工作区、60s超时、输出/退出码）、`make_presentation`（直接生成 .pptx 到工作区）、`make_document`（.docx/.md/.txt）。所有路径 resolve 后强制留在工作区内；拒绝 `../` 逃逸。
- `build_agent_loop` 支持 `extra_tools` 与 `max_observation_chars`；`_AgentWorker` 支持 `workspace_dir` 并加入工作区工具（项目模式观测上限 6000）。`SubagentManager` safe_tool_names 继续覆盖新工具。
- 单模型对话新增“本地项目模式（实验）”复选框、工作区路径、选择/打开工作区按钮。勾选后发送走 `_AgentWorker`（可与双模型协作叠加）：模型在聊天气泡里显示 write_file/run_python_file/make_presentation 等真实工具调用与结果；系统在 goal 追加工作区与“必须真正创建文件”的指令。
- `run_python_file` 在源码运行时用 sys.executable；PyInstaller exe 运行时会找 PATH 的 python/python3/py，找不到就明确报错，仍可写文件/生成 PPT/Word（未打包第二个 Python 运行时）。
- 手工集成测试（fake 主模型 + 真实工作区工具）验证：write_file 创建 hello.py、make_presentation 生成 30KB pptx、run_python_file 返回脚本输出；PPT/脚本生成路径均在指定工作区。新增 2 项测试，共 77 项。

### v2.6.0-real-document-files（2026-12-21）
- 新增 `perchlm/core/document_files.py`：真正生成 `.docx`（python-docx，标题/要点/来源排版）和 `.pptx`（python-pptx，深色封面 + 按 Markdown 标题分页的内容页 + 来源页）；同时支持 Markdown/TXT。PPT 无标题时自动按句子/段落拆页（每页最多 4-8 条）；输出默认到 `~/.perchlm/exports/`。
- 单模型对话输入区增加 **文件输出** 下拉框（不自动生成 / Word 报告 / PPT 演示）：发送时自动给模型附格式要求；回答完成后自动生成文件并弹出“打开文件/打开文件夹”。同一选择也作用于对话内双模型协作（在 goal 末尾附加格式要求；答案生成后用最终回答生成文件）。
- 每条助手回答底部从“保存为文件”升级为 **📄 生成 Word / PPT / 文件**：可选 Word/PPT/Markdown/TXT；会从协作气泡中提取“最终回答”正文，不把整段协作日志写进报告。
- 依赖新增 python-docx / python-pptx / Pillow / lxml / XlsxWriter；`PerchLM.spec` 显式收集 docx/pptx 及其包内默认模板数据，避免 onefile exe 运行时报找不到模板。requirements 增加 python-docx/python-pptx；licenses 补 python-pptx、XlsxWriter 许可文本。
- 新增 `tests/test_document_files.py` 3 项测试，共 75 项；系统 Python 环境已安装/整理依赖，实测生成 docx、pptx、md、txt。
- 之前“不能生成文件”的根因：本地模型本身只是文本模型，没有磁盘/Office 工具；v2.5.2 只做了 Markdown/TXT 保存。本版由应用层真正排版 Word/PPT，模型负责写内容与格式要求，应用负责落盘。

### v2.5.2-chat-collab-and-answer-files（2026-12-21）
- 单模型对话直接增加“双模型协作”复选框 + 子模型/角色下拉框；发送后走 `_AgentWorker`，主模型、子模型的搜索判断、工具列表、步骤、委派任务、返回结果和最终回答全部写回当前聊天气泡（`ChatMessage`）。同一套自动子模型启动/停止与退出清理。旧扩展中心页面继续保留。
- 子模型选择修复：不会因空初始刷新而停在“先下载/导入另一个模型”；当前主模型自动排除；切换主模型时刷新。
- 单模型每条助手回答增加 `💾 保存为文件` 链接（Markdown/TXT，含来源）；扩展中心协作页增加“保存回答为文件”按钮（最终回答 + 目标 + 联网结果）。模型本身不直接写盘，避免任意文件写入风险。
- 联网结果增强：`websearch.fetch_page_excerpt/_page_text_from_html/enrich_search_results` 抓取前 2 条网页正文摘录（每页约 900 字，去除脚本/样式、检测 GBK/UTF-8），应用于单对话、双模型对比、扩展中心协作、web_search 工具。实测北京天气从标题提升为真实天气预报数据。
- 主智能体带 `delegate_task` 时的系统提示增加“目标提到子模型/委派时必须先调用 delegate_task”的要求；聊天内协作完成时若实际委派 0 次会在气泡下方显示警告。
- 新增 1 项网页摘录测试，共 72 项；手工集成验证：聊天内勾选协作、真实 1.5B 子模型启动并返回、主模型收到后汇总、线程干净退出。

### v2.5.1-agent-and-arena-web-search（2026-12-21）
- “双模型协作”简单界面新增联网搜索复选框（默认勾选）：沿用 `plan_agent_search`/`plan_search` 的默认检索和本地豁免判别；运行前自动搜索并把 strict source context 交给主智能体；主/子智能体也可调用新增的 `web_search` 工具；UI 显示搜索词、结果数量、来源标题。
- 简单角色的显式工具白名单自动附加 `web_search`（启用联网时）；`build_agent_tools`/`build_agent_loop` 支持 web_search handler 和安全的 safe_tool_names；搜索失败时注入不得编造约束。
- “双模型并排对比”改成“左侧=当前对话模型 + 右侧=本地模型下拉框（自动启动 CPU 子模型）”；保留“高级：手动接口”两个 URL 的旧方式。新增联网搜索复选框（默认勾选）：共享一次搜索/同一份 strict source context，两个模型独立流式输出；状态栏显示搜索词/结果数/标题，失败显示不得编造。右侧模型在对比结束/错误/关闭窗口时自动停止。
- 新增 1 项测试，共 71 项。

### v2.5.0-local-two-model-mode（2026-12-21）
- 新增“双模型协作”简单界面：扩展中心该页签默认只显示子模型下拉框、协作角色、目标、运行/停止；高级多子智能体配置折叠到“高级设置”按钮后面。选择子模型时默认自动启动第二个本地模型，无需手动填 endpoint/API Key/模型名。
- 新增 `perchlm/core/local_team.py`：`LocalSubagentServer` 自动选择空闲端口、启动 CPU 模式 llama-server（2048 上下文、4 线程、本机 API Key）、等待 `/health` 并按时限启动；任务结束/失败/关闭窗口自动停止；简单角色预设为资料检索员/复核员/通用助手。
- `_AgentWorker` 改为线程内启动子模型、再构建子智能体管理器；新增 `tools_sig`；子模型启动期间点“停止”会取消等待。
- 修复简单模式与高级配置冲突：已启用高级子智能体时默认不自动选中子模型；`agents.json` 高级配置仍保留。
- 新增 2 项测试，共 70 项。已实测 Qwen2.5-1.5B 子模型在本机 11436 自动启动、返回结果并停止。

### v2.4.3-multi-agent（2026-12-21）
- 合并 WorkBuddy 交付的主/子智能体模块：新增 `perchlm/core/subagents.py`，扩展 `tool_agent.py` 的委派工具注入与 `LocalAgentModel` 的 endpoint/模型/超时/取消支持，扩展 `extensions/agent/loop.py` 的自定义系统提示词、取消传播和委派不重试规则。
- “扩展中心 → 智能体（实验）”增加子智能体管理：列表、添加/编辑/启用/禁用/删除；配置存 `~/.perchlm/agents.json`；默认的“资料检索员（示例）”“复核员（示例）”默认禁用。每轮最多 3 次委派、子智能体不能继续委派、结果截断，主智能体停止可传递到子智能体。
- 审查时修复：中间工具失败但模型最终已完成的子任务不再被误判为失败；界面事件回调失败不再打断委派；补充 6 项无网络测试。
- 当前仍只做串行委派；独立 endpoint 需用户自己提前启动服务，不会自动拉起多个 llama-server。
- 测试增至 68 项。

### v2.4.2-inference-metrics（2026-12-21）
- 解析 llama-server SSE 最后一条 chunk 的 `timings`，记录缓存命中数、总提示词 token、生成 token 和 `predicted_per_second`；兼容仅有 `usage` 的 OpenAI 接口。
- 对话输入区上方增加“本轮推理”统计，每条助手消息底部持久显示缓存命中与生成速度；监控页接收精确速度并显示最近一轮缓存命中。
- 测试增至 62 项。

### v2.4.1-brand-icon（2026-12-20）
- 新品牌图标：深色圆角方块 + 青蓝渐变的小鸟停在芯片式栖木上，尾羽在栖木后方，栖木下方保留电路引脚。设计稿为 `assets/PerchLM_icon.svg`，同时生成 1024/512/256/128/64/48/32/24/16 像素 PNG 和透明底多尺寸 `PerchLM.ico`。
- 应用图标接入：`.spec` 把 `PerchLM.ico` 作为数据文件打包，启动时用 QIcon 设为应用/窗口图标；桌面快捷方式、任务栏和欢迎窗口使用同一图标。
- 测试仍为 61 项。

### v2.4.0-rename-to-perchlm（2026-12-20）
- 产品更名为 **PerchLM（栖木）**：窗口标题、应用显示名、exe、源码包、启动脚本、文档、MCP server 名称、日志路径和用户 agent 文案统一更新；Python 包从 `localaibox` 改名为 `perchlm`，测试文件为 `tests/test_perchlm.py`。
- 数据目录从 `~/.localaibox` 迁到 `~/.perchlm`：首次启动整体移动旧目录，并递归改写 JSON 里的绝对路径（config、模型索引、会话等），保留模型、会话、知识库、插件配置和 API key；旧目录已存在且新目录也存在时不覆盖，避免误删。
- 应用显示、设置页、知识库/MCP 提示词和扩展管理中的产品名同步换成 PerchLM。
- 测试增至 61 项。

### v2.3.0-mmproj-companion（2026-12-20）
- Qwen2-VL 内置模型增加 mmproj 伴生下载：同一队列下载主模型和 `mmproj-Qwen2-VL-7B-Instruct-f16.gguf`（1.26GB、SHA256、hf-mirror 主源、官方站备用）；主模型已存在时只补下缺失的 mmproj。
- 视觉模型硬件适配估算计入 mmproj 体积；下载确认框列出伴生文件；队列行标注“视觉投影”；mmproj 不进入模型库独立列表。
- llama-server 启动时若模型目录存在 mmproj 自动追加 `--mmproj`；mmproj 路径纳入服务复用比较，下载后重启服务可生效。
- 顶部硬件卡改为探测实际 llama-server 设备，显示 llama.cpp Vulkan/CPU 等真实后端，不再误标 CUDA。
- 测试增至 60 项。

### v2.2.0-default-search（2026-12-20）
- 联网模式改为“默认检索”：只有 SearchPlan.local_only（问候、元问题、代码、翻译、写作、数学、日期）或分类器高置信度闲聊/吐槽才跳过。模型 need_search 不再能否决未知事实问题。
- 分类器降级为可选的本地跳过器；即使它判成 casual，只要不是高置信度或问题命中事实意图，仍然检索。
- SearchPlan 增加 math/date 本地意图与 local_only 字段；“你好”“1+1等于几”“翻译这句话”不搜，“北京天气”“ChatGPT 是谁开发的”必搜。
- 用户此前反馈“需要联网”的同一条问题，在联网模式下优先强制检索，不再被本地豁免推翻。
- 测试增至 58 项。

### v2.1.3-ai-product-facts（2026-12-20）
- AI 产品归属/对比问题强制检索：ChatGPT/GPT、Claude、Gemini、通义千问/Qwen 等产品名出现且不是代码/翻译/写作任务时，intent=ai_product、need_search=true，检索词自动带上开发公司。
- 运行时附上产品归属事实对照，明确 ChatGPT=OpenAI、Claude=Anthropic 等，避免把 ChatGPT 说成 Anthropic 的产品。
- “你直接说你俩谁强”这类省略产品名的对比追问会从上一条用户问题延续产品主语并检索。
- 测试增至 57 项。

### v2.1.2-upload-and-backend-fixes（2026-12-20）
- 对话页“上传图片”改为“上传文件”菜单：文本/代码、PDF 可用；图片只有视觉模型+mmproj 才启用；音频/视频灰显。
- 非视觉模型发送对话时不再携带历史图片（修复一次图片 500 后所有后续消息连环 500）；纯文本模型会被阻止上传图片；视觉模型存在 mmproj 时 llama-server 自动追加 `--mmproj`。
- 推理后端预检改为 `is_file()`，空 custom 后端直接返回中文错误，不再把当前目录当可执行程序；`Popen` 异常被捕获并显示，不再触发未捕获异常崩溃。
- 模型库后端下拉框中未安装/未配置的 vLLM、Ollama、custom 灰显并给出提示；默认 llama.cpp。
- 模型库扫描忽略 mmproj 文件，不把它当独立模型。
- 测试增至 56 项。

### v2.1.1-same-entity-dedup（2026-12-20）
- 搜索上下文改为“先合并同一对象”：按职业、年龄、账号、作品等判断，同一主播不同平台页面不拆成两个人；具体事实冲突才列同名人物。
- 用户纠正上一轮回答时，回答规则和独立思考提示都要求先接受纠正并合并旧结论，不重复旧错误。
- 用实际“陈泽”四来源复测：旧提示会拆成“抖音主播/英雄联盟主播”两条，新提示合并成一条并引用 [1][2]。

### v2.1.0-search-plan（2026-12-20）
- 新增结构化检索计划 `SearchPlan`：意图、主语、属性、时间、检索词、备选词、need_search、confidence、reason。
- 规则 veto：代码/翻译/写作/元问题即使分类器误判需要联网也不检索；事实性问题在开关开启时强制检索。
- 槽位化检索词：天气/人物机构介绍/成立时间/职务/价格/赛事/新闻；追问只延续上句主语；天气错字规范化。
- 搜索结果相关性门禁：主语+意图词不匹配的泛百科/城市页直接过滤，不进入模型上下文，不作为参考来源展示。
- 追问反馈对话框显示检索意图/检索词；新增 4 项检索计划测试，测试总数 53。

### v2.0.10-weather-query（2026-12-20）
- 修正天气类查询规范化：“北京这两天气”“北京这两天天气怎么样”等会重建为“北京 天气”，避免搜索引擎只按“北京”返回泛结果。
- 保留“北京今天天气”等带明确日期的天气查询语义；其他问题词（介绍、是谁、怎么样等）继续清理。
- 测试 49 项断言扩展（总数不变）。

### v2.0.9-grounded-search（2026-12-20）
- 联网开关开启且问题属于事实性查询时，强制联网检索，不再由分类器单独决定。
- 追问检索词结合上一句用户问题，例如“成立时间错了啊”会带上“漯河国际教育学园”；用“介绍一下…”开头的带新主语问题不会拼旧问题。
- 删除联网上下文里“结果不相关就按自己的知识回答”的旧规则，改为只能依据检索结果；结果不足必须说“没有找到可靠信息”，不得补人物、学校、年份、职务。
- 检索来源始终展示；模型未采用/未确认使用检索资料时在消息下方显示警告。
- 增加同名歧义提示，避免把同名人物硬说成某个校长/身份。
- 测试增至 49 项。

### v2.0.8-incremental-streaming（2026-12-19）
- 流式正文不再每个 token 调用 `setHtml`；在不可见定位符前用 `QTextCursor` 增量追加文本，聊天区不再整块重排。
- 思考/推理 token 不再逐 token 重绘；首个正文 token 只做一次整页渲染，随后增量更新；请求结束后统一完整渲染。
- 思考计时器不再每 500ms 重绘聊天区；静态“正在思考”提示保留。
- 测试增至 48 项（新增流式定位符/换行追加回归）。

### v2.0.7-date-and-streaming（2026-12-19）
- 每次请求把本机当前日期时间（含时区）和联网开关状态注入用户消息末尾；日期类问题不再依赖模型训练数据中的旧日期。
- 旧默认系统提示“请准确、简洁、自然地回答”自动迁移为允许长文完整输出的新版本；用户自定义系统提示不迁移。
- 流式 token 的 chat HTML 重绘由每 token 一次改为最长 60ms 一次，降低聊天区抖动/重影。
- 测试增至 47 项。

### v2.0.6-fastest-source（2026-12-19）
- 多源下载开始前各读 512KB GGUF 文件头并测速，自动选更快的渠道（魔搭/HF 镜像）；测速无效时保持原顺序。
- 队列行显示最终选中的下载源；下载中途所选源失败仍自动回退备用源并重新校验 SHA256。
- 测试增至 45 项（新增快源选择回归）。

### v2.0.5-model-choice-and-mirrors（2026-12-19）
- Qwen2.5-7B、Qwen2.5-14B/32B、Llama-3.2-3B、Llama-3.1-70B 从 hf-mirror 主源切到魔搭 ModelScope（同文件、同 SHA256），HF 镜像作为备用；内置模型 9/10 默认走魔搭。
- 用户明确要求写文章/论文/故事/代码或指定篇幅时，问答提示词不再用“简洁”压制长文输出（1.5B 模型能力仍有限）。
- 测试增至 44 项。

### v2.0.4-download-sources（2026-12-19）
- 10 个内置模型补齐 SHA256，旧市场缓存自动升级。
- 增加每模型备用源：魔搭 → HF 镜像、HF 镜像 → Hugging Face 官方站；联网搜索模型也带另一侧备用地址。
- 下载器支持按备用源所属代理配置重试；切换源会清理旧分片并重新做 SHA256 校验。
- 测试增至 43 项。

### v2.0.3-release-hardening（2026-12-19）
- 补 `licenses/` 目录与 `licenses/README.md`：Python、PyInstaller、pypdf、psutil、llama.cpp、PySide6/Qt LGPL/GPL 文本；Qt 自带第三方组件声明仍待补全（已标注）。
- 本地 API key 改为每机随机生成并持久化，旧默认 key 自动轮换；自定义 key 保留。
- 增加未捕获异常 crash.log 记录与窗口错误提示；扩展中心可打开许可证/日志/数据目录。
- 首次启动增加一次上手指引；窗口标题去掉“完整版”，使用 `APP_VERSION=2.0.3`；实验/未验证/手动更新限制在 UI 与文档中明示。
- requirements 移除未使用的 httpx/nvidia-ml-py；测试增至 40 项。

### v2.0.2-no-console-flash（2026-12-19）
- 修正单 exe 打包：主程序改回窗口子系统，去除 console 子系统导致的启动时黑框闪现；`--mcp-server` 仍可正常用 stdio（MCP 客户端会传入管道）。
- 以窗口 EXE 实测：stdin/stdout 管道可用；MCP 模式工具列表与调用均通过。

### v2.0.1-one-exe（2026-12-19）
- 把 stdio MCP Server 合并进主程序：`PerchLM.exe --mcp-server`，不再需要单独交付 `PerchLMMCP.exe`。
- 主程序 exe 改为 console 子系统 + `hide_console='hide-early'`，桌面启动隐藏独占控制台；扩展中心“添加本机 MCP 服务”改用主程序自身路径加参数。
- 文档同步更新，移除独立 MCP exe 的交付说明。

### v2.0.0-ext-integrated（2026-12-19）
- 合并七大扩展模块并接入主程序：知识库/RAG、插件、MCP、智能体、平台适配、更新器、签名发布脚本与文档。
- 新增扩展中心页面、对话知识库注入、PerchLMMCP 服务端入口。
- 修复 Windows SQLite 连接泄漏、MCP 子进程管道/风险默认值、插件路径校验、智能体异常与循环、更新器回滚等缺陷。
- 自动化测试从 24 项（合并后首轮）扩展到 38 项。

### v1.0.0-ext（2026-12-19）
- 原始独立扩展包，仅含扩展代码、测试与文档；本机首轮测试 2 项失败（见第 3 节）。

### v3.1.0-execution-strategies（2026-12-22）
- 新增 `perchlm/core/agent_execution.py`：`ModelProfile`、`TaskContext`、`ExecutionCallbacks`、`ExecutionStrategy`、`FreeAgentStrategy`、`LongformStrategy`、`PlainAnswerStrategy`、`GuidedProjectStrategy`、`RunOrchestrator`。`extensions_page._AgentWorker.run` 改为调用 `_execute_with_orchestrator`，原内联控制流删除；自由/长文/fallback 行为保持。
- 自动路由：≤8B 小模型 + 点名的多个文本/代码文件 → guided；长文优先；强/未知模型、Office 文档 → free；用户可通过 `AppConfig.agent_execution_mode`（auto/free/guided）覆盖并在状态行看到策略。
- Guided：子模型普通短对话复核（`SubagentManager.delegate_plain_review`，不再注入整包工具/JSON 协议）；复核占位词拒绝+重试；JSON 由原始输出解析（`_plain_model_answer(..., extract=False)`，修复合法 JSON 被正文提取清空的 bug）；脚本 AST 校验、真实运行、输出内容验收（冠军/来源数量）、重写/受限骨架兜底；README 覆盖写和“运行结果”补齐；子模型默认 3200 字/512 输出预算。
- `SubagentManager.delegate` 支持内部 `tool_names` 限定（普通路径保持）；`AgentRunResult` 增加 strategy/route/detail 元数据；诊断 finish 记录 strategy、route_reason。
- 测试：新增 `tests/test_agent_execution_strategies.py` 20 项 + 占位复核回归 1 项；旧 208 项中一个接线断言更新到新架构；共 **229 项全绿**；fake 13/13；release gate 2/2；布局/滚动冒烟通过。
- 真实模型验证：`tools/real_model_project_smoke.py` 新增；Qwen2.5-7B + 1.5B 在隔离工作区自动 guided，子模型实际复核成功，3 个文件本轮更新，脚本 exit_code=0 且输出含冠军/来源数量，旧文件自动备份；`REAL_E2E_PASS True`。
