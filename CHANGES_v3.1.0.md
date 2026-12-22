# PerchLM v3.1.0 变更说明：策略化执行架构 + 引导式项目执行

日期：2026-12-22。基线为 v3.0.2 最终包（208 项测试）。
本版本是对任务书主线 A 的直接实现；模型库路径/下载/迁移（任务书 B）未在本版改动。

## 1. 新架构

新增 `perchlm/core/agent_execution.py`：

- `ModelProfile`：从模型名/GGUF 元数据识别参数规模，分为 small（≤8B）、large、unknown，不按具体模型名硬编码。
- `TaskContext`：原始请求、loop 提示、工作区、预搜索资料、开始前文件快照、协作设置、模型画像、执行方式等。
- `ExecutionCallbacks`：worker 提供的窄接口（run_loop、run_longform、plain_answer、execute_tool、delegate、delegate_review、emit_step、emit_notice），策略不依赖 Qt。
- `ExecutionStrategy` 协议与四个实现：
  - `FreeAgentStrategy`：原自由工具循环 + 双模型未委派时自动补位，行为保持。
  - `LongformStrategy`：继续调用原 `_run_longform_workflow` 固定阶段机。
  - `PlainAnswerStrategy`：工具循环失败后的预搜索纯文本兜底，结果仍必须是 `fallback`。
  - `GuidedProjectStrategy`：小模型多文件项目任务的分步引导执行。
- `RunOrchestrator`：选择策略 → 执行 → Free 失败降级 → 工作区硬验收 → 自动补做一次 → 最终状态/诊断元数据。
- `extensions_page._AgentWorker` 已改成薄适配层，只负责准备工具/模型/搜索与转换回调；原 11KB 的内联控制流删除，核心逻辑可单测。
- `AgentRunResult` 增加 `execution_strategy / route_reason / deliverable_detail` 字段；诊断 finish 记录 strategy/route_reason。
- 对话页“文件输出”旁增加执行方式：**自动（推荐）/ 自由工具循环 / 分步项目执行**；配置项 `agent_execution_mode`，默认 auto；状态行显示本轮策略。
- 自动路由：小模型（≤8B）且点名多个文本/代码文件（json/md/py/csv/txt/html/yaml/xml/js/css）才走引导；长文阶段机优先；强模型/未知模型/Office 文件仍走自由循环；用户可手动覆盖。

## 2. 引导式项目执行

只用于小模型的多文件项目任务，不做普通聊天和强模型的万能固定流水线：

1. 先委派子模型复核（题目要求子模型时，复核失败直接 `incomplete`，不生成假成功）。
2. 子模型复核走普通 chat completion：不注入整包工具说明和 JSON 协议示例；`SubagentConfig` 增加 `max_prompt_chars`（默认 3200）与 `max_output_tokens`（默认 512）。原 `delegate_task` 正常路径保持。
3. 复核文本拒绝“最终正文/最终回答/一致”等占位词；第一次不行会用更具体的短提示重试一次；仍不行则如实失败。
4. `.json` 文件由主模型按资料抽取，程序用 `extract_json_object` 解析并写文件；查不到可写“未查到”，禁止编；失败重试一次，再失败停止（不继续跑旧数据）。
5. `.py` 文件由主模型生成代码，先做 `ast.parse`，写入后真实 `run_python_file`；退出非 0 或语法错会带错误/旧代码让模型重写一次；仍不行用受限标准库骨架做最后一次真实运行（仅当任务有点名 json + md 且要求打印）。
6. 脚本输出验收：题目写“输出含冠军”时，实际输出必须含 JSON 中的冠军值；“来源数量”必须出现且数字要与 JSON 的 source/sources/来源 一致。只退出 0 不够。
7. Markdown 报告若含“运行结果”要求会补齐标题；脚本改写 README 时要求覆盖写 `w`，不再重复追加。
8. 最后仍由 `RunOrchestrator` 用 `workspace_acceptance` 做文件指纹/脚本运行硬验收；通过才是 `completed`，否则 `incomplete` + 缺项明细。

## 3. 真机验证中修掉的真实 bug

- `_plain_model_answer` 过去总是做“可交付正文提取”，会把合法的 `{"冠军":"诺斯科娃",...}` 当协议 JSON 清空，导致引导策略永远写不出 data.json。现在 `extract=False` 保留原始输出；PlainAnswerStrategy 自己再做正文提取。
- 子模型复核原走完整 AgentLoop，1.5B/2048 上下文被全部工具提示挤爆 → HTTP 400；改成普通短对话调用并限制输出。
- 1.5B 在 Agent 协议提示下只输出“最终正文”或截断 JSON；新复核路径不再带 JSON/工具协议，占位词仍会被拒绝。
- 脚本输出缺“来源数量”仍被旧门禁当完成；已加输出内容验收与重试/骨架。
- 写报告脚本用追加模式导致重复段落；提示词要求覆盖写，Markdown 也加标题补齐。

## 4. 验证

- `py -3.12 -m unittest discover -s tests` → **Ran 229 tests … OK**（v3.0.2 的 208 项全部保留；一个旧接线断言随代码搬家更新到新文件；新增 `tests/test_agent_execution_strategies.py` 20 项 + `test_subagent_protocol_guard.py` 1 项）。
- `tools/fake_gateway_acceptance.py` → 13/13；`tools/release_gate.py` → 2/2 PASS。
- `tools/ui_layout_smoke.py` → errors []；`tools/ui_scroll_smoke.py` → PASS。
- 真实模型（本机 Qwen2.5-7B-Instruct Q4_K_M 主 + Qwen2.5-1.5B-Instruct Q4_K_M 子，4096 上下文；隔离临时工作区预置旧 data.json / summarize.py）：
  - 最终轮 `tools/real_model_project_smoke.py` → `REAL_E2E_PASS True`，退出码 0，耗时约 28 秒。
  - 自动路由为 `guided`；子模型复核实际成功并给出“诺斯科娃 / 捷克 / 21 岁 / 依据[1][2][3]”。
  - `data.json` 本轮更新为诺斯科娃/21岁/捷克 + 3 条 sources；`summarize.py` 本轮更新并真实运行，输出“冠军：诺斯科娃…来源数量：3”，exit_code=0；`README.md` 本轮生成含“运行结果”。
  - 旧 data.json 与 summarize.py 覆盖前均有 `.perchlm_backups` 备份。
  - 此前第 1–4 轮真机分别暴露并用于修复：JSON 被正文提取清空、子模型 HTTP400、占位复核、缺输出来源数量；没有把失败轮写作通过。
- 注：真实模型通过不构成对所有题面/所有小模型的保证；模型仍可能失败，但失败会如实 `incomplete`，不再假 completed。
