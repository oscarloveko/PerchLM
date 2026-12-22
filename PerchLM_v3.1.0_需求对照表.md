# PerchLM v3.1.0 需求/验收对照表（执行架构重构）

日期：2026-12-22。历史 v3.0.2 的 12 条需求见包内 `PerchLM_v3.0.2_需求对照表.md`，本版未回退那些保护。

| 需求 | 状态 | 证据 |
|---|---|---|
| 把 `_AgentWorker.run` 的控制流拆为策略 + 总控 | 🟢 | `perchlm/core/agent_execution.py`：`ExecutionStrategy`、`FreeAgentStrategy`、`LongformStrategy`、`PlainAnswerStrategy`、`GuidedProjectStrategy`、`RunOrchestrator`；worker 只调用 `_execute_with_orchestrator` |
| 自由工具循环/长文阶段机/预搜索 fallback 原行为不回归 | 🟢 | 208 项旧测试保留；`test_agent_execution_strategies.py` 覆盖自由自动补位、长文优先、Plain fallback；全套 229 项通过 |
| 小模型项目任务自动走引导策略 | 🟢 | `ModelProfile` 从名称/GGUF 识别 ≤8B；`RunOrchestrator.choose_strategy` 自动路由；`test_auto_routes_small_multifile_project_to_guided`、`test_auto_routes_large_model_to_free` |
| 强模型保留自由循环，不做万能固定流水线 | 🟢 | 大于 8B/unknown 自动 free；手动 free 覆盖；Office 文件不走文本 guided；自由循环保留工具自主 |
| 用户可选择自动/自由/分步 | 🟢 | `AppConfig.agent_execution_mode`；对话页 `execution_mode_cb`；状态行会显示本轮策略 |
| 引导策略真实写文件、运行脚本、硬验收 | 🟢 | `GuidedProjectStrategy` 调 `write_file`/`run_python_file`，`evaluate_workspace_deliverables` 总控验收；失败→incomplete；`test_guided_writes_and_runs_real_files` |
| 只写 JSON / 脚本失败 / 重复调用不假 completed | 🟢 | JSON 解析失败重试后 incomplete；脚本 AST/运行失败重写或骨骼兜底；最终 incomplete |
| 脚本退出 0 还不够，要检查题目明确输出 | 🟢 | `_validate_run_output` 检查冠军名字与来源数量；`test_missing_source_count_is_repaired_not_accepted` |
| 子模型复核适配 2048 上下文，拒绝占位词 | 🟢 | `SubagentConfig.max_prompt_chars=3200/max_output_tokens=512`；`delegate_plain_review` 普通短对话；`subagent_deliverable_text` 拒“最终正文”等；`test_plain_review_uses_plain_chat_without_tool_protocol`、`test_placeholder_review_is_retried_with_specific_prompt` |
| 题目明确要求子模型但复核失败 → 不完成 | 🟢 | `TaskContext.requires_subagent`；Guided 先复核，失败直接 incomplete；`test_required_subagent_failure_is_incomplete_not_file_success` |
| 真机验证 | 🟢 | `tools/real_model_project_smoke.py` → `REAL_E2E_PASS True`（2026-12-22 12:21）；Qwen2.5-7B + 1.5B，自动 guided；复核成功；3 文件本轮更新；脚本 exit_code=0，输出含“冠军：诺斯科娃”“来源数量：3”；旧文件有备份 |
| 自动测试/发布门/UI | 🟢 | `unittest discover` 229 OK；fake 网关 13/13；`release_gate.py` 2/2；`ui_layout_smoke.py` errors []；`ui_scroll_smoke.py` PASS |
| 旧文件/旧工作区可复用 | 🟢 | 验收比较 mtime/size/sha1；覆盖前 `.perchlm_backups`；真机预置旧 data.json/summarize.py 已更新且产生备份 |
| 任务书 B：模型库根路径/下载/迁移/扫描/删除 | ⚪ 未做 | 独立模块，任务书排在主线之后；本版未改；历史用户手册已有部分下载能力，接手时先核对 |

## 说明

- 本版不保证 7B/1.5B 对所有题都一次成功；保证失败时不假 completed。真机成功是特定题面/模型/环境的结果，但修复来自通用失败链路。
- 验证命令：
  - `py -3.12 -m unittest discover -s tests`
  - `py -3.12 tools/fake_gateway_acceptance.py`
  - `py -3.12 tools/release_gate.py`
  - `py -3.12 tools/real_model_project_smoke.py`（需要本机 7B/1.5B；可用环境变量覆盖路径）
