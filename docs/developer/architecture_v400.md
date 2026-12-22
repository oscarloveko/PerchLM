# v4.0.0 开发者架构

## 三层拆分
- **ExecutionPolicy**（`perchlm/core/execution_policy.py`）：重试次数、自动运行脚本、严格度、超时、确认要求、原因码；
  由实测能力画像（JSON 遵循/工具格式/代码修复 6 个微任务，按模型哈希+量化+上下文缓存）＞带衰减历史成功率＞参数量决定。
- **TaskRecipe**（`perchlm/core/recipes.py` + `GuidedProjectStrategy`）：`research_report` / `edit_existing` /
  `data_summary` / `longform`  DAG 步骤；新增任务形状 = 注册 recipe，不改 Orchestrator 条件分支。
- **DeliveryContract**（`perchlm/core/delivery_contract.py`）：运行开始前确定性提取 v1 JSON，
  六种受控检查（json_schema / stdout_contains_ref / stdout_number_equals / citations_resolve /
  markdown_section / no_unintended_changes）+ 语义 soft；引用只支持 `$.field` 与 `count($.field)`。
  别名表在 `contract_lexicon.json`（数据驱动），验收器不含题材/事实关键词特判。

## 信任根数据流
```
用户请求 -> extract_contract() -> run_manifest.contract
   -> StagingSession(workspace copy) -> tools()（写台账 + Job Object + import 白名单）
   -> recipe.run() -> evaluate_contract(staging, ledger, checks)
   -> 全部硬检查通过 ? commit(契约内产物 + 备份) : incomplete（工作区零修改）
   -> write_run_manifest() + write_sanitized_manifest()
```
- `ArtifactLedger` 用 `{path, sha256, writer_step, input_hashes, run_id, bytes, mtime}` 记账；
  `run_python_file` 前后快照 diff 把脚本自身写入也记入。验收以台账为准，文件系统 diff 只辅助 unintended 检查。
- 定向修复只重写失败检查的 `repair_target`；已通过产物哈希变化会被标记 `repaired_passed_artifact_rewritten`。
- 必需子模型失败是结构型原因码 `subagent_required_failed`，不允许靠契约定向修复“补”成 completed。

## 服务层与 UI
- `perchlm/core/services.py`：`SettingsStore` / `SessionService` / `RunController` / `ModelLibraryService`；
  Qt 页面只做信号转发。
- `perchlm/ui/pages/run_manifest_dialog.py`：逐条展示检查、证据、source_span、台账与暂存路径。
- `perchlm/core/longform_runner.py`：长文阶段机编排在 core；`extensions_page._run_longform_workflow` 只做适配。

## 关键模块索引
| 领域 | 文件 |
|---|---|
| 契约 | `perchlm/core/delivery_contract.py`, `contract_lexicon.json` |
| 台账 | `perchlm/core/artifact_ledger.py` |
| 暂存/提交 | `perchlm/core/staging.py` |
| 运行清单 | `perchlm/core/run_manifest.py` |
| 策略/校准 | `perchlm/core/execution_policy.py` |
| Recipe | `perchlm/core/recipes.py`, `agent_execution.py` |
| 安全 | `perchlm/core/security_containment.py`, `docs/developer/security_boundaries_v400.md` |
| 来源 | `perchlm/core/source_registry.py` |
| 模型库 | `perchlm/core/model_library.py`, `atomic_store.py` |
| 评测 | `tools/real_model_eval.py`, `eval_cases/*.json` |
| 发布 | `tools/build_release_v400.py` |

## 测试口径
- `py -3.12 -m unittest discover -s tests`：回归 + 新增 Contract/Ledger/Staging/Security/ModelLibrary/Recipes/Search 测试。
- `py -3.12 tools/real_model_eval.py --fake`：脚本化故障注入，false_completed 必须为 0。
- `py -3.12 tools/real_model_eval.py --subset release --repeats 3`：真实模型发布子集，报告 JSONL/MD。
- 旧“229 项全绿”只作为内部回归指标，不再作为真实成功率卖点。

## v4.0.1 交付修正（2026-12-22）
- 发布脚本只认最后一行 `RELEASE GATE SUMMARY`，不再误读 fake 网关的 `13/13`；默认发布门实际计数为 3/3。
- 真实评测报告规范化归档到 `eval_reports/v4.0.1_release/` 与源码 `eval_results/v4.0.1_release/`，包含每次运行的 `run_manifest.json` 及脱敏版；`run_dir` 落在评测目录内。
- 正式运行 manifest 默认保存到 `app_home/runs/<run_id>/`，不再只留在临时目录。
- 真实评测必须写入并绑定最终 exe SHA256；发布脚本校验不一致就拒绝成功发布。
- Guided 策略、Recipe 选择与骨架不再含“冠军/来源数量”等题面关键词；字段别名仅在数据驱动 `contract_lexicon.json`。
- UI 拆分：聊天视图构建 `chat_view_builders.py`、消息渲染 `chat_message_rendering.py`、扩展各 Tab 构建 `extension_tab_builders.py` 为 mixin；行为不变，有布局/滚动冒烟验证。
- 源码包不含易变的 `ui_shots/`；SHA256SUMS 在全部文件定稿后生成并自检。交接 zip 附 `git_history.bundle`（含 v3.1.0 与最终 tag）。

## v4.0.2 真实长文报告修复（2026-12-22）
- `RunOrchestrator` 只在策略自身 `completed` 且硬契约通过时提交/标记 completed；长文阶段机 error 保持 incomplete，绝不把“无契约文件的 no_unintended_changes 通过”当作完成。
- 主题清洗去掉报告请求的量词“个”；主题锚点连接词包含“跟”。报告请求 `梅西跟c罗谁更强 给我个报告` 的主题为 `梅西跟c罗谁更强`，正文 `梅西和C罗谁更强` 可通过。
- 长文成功生成的时间戳产物（`writer_step=longform_workflow`）自动纳入本轮契约 artifacts，因此既不被判为额外改动，也会被暂存提交与备份。
- 真实评测运行器自动选择空闲的主/子模型端口，不与用户正在运行的 PerchLM 实例冲突。
- 白名单内标准库脚本允许相对路径 `open()` 读写当前暂存区；更严格状态门暴露并修复了 D01 脚本被误拦却曾误判通过的问题。`eval/exec/compile/__import__/getattr` 等动态访问和子进程仍禁止。

## v4.0.3 长文协作与文件定位（2026-12-22）
- `run_longform_workflow` 不再无条件用“通用助手”做短报告提纲：默认 assistant 且约定字数 <1200 时直接跳过（非必需子模型步骤），由主模型依据已检索资料写作；reviewer/researcher 角色或 ≥1200 字长报告仍可使用子模型提纲/复核。子模型提纲失败继续被 `LongformWorkflow` 捕获、不阻断写作。
- 聊天消息渲染遇到 `【已生成文件】` 时增加 `openfolder:{idx}` 链接，`ChatPage._on_chat_anchor_clicked` 打开该文件父目录；路径不存在给出明确提示，不改文件本身。
- 真机定向题 L03 覆盖“双模型协作已勾选但默认通用助手短报告”路径，验证不强制委派且正常 completed。

## v4.1.0 对话页信息层级改版（2026-12-22）
- 默认简洁：`AppConfig.advanced_mode` 默认 False 持久化；ChatPage `set_advanced_mode` 控制右栏/接口条/scope 横幅/高级选项 widget/指标/手动接口；MainWindow 硬件卡默认一句人话、详情与重新检测按钮收进高级。
- 模式映射集中在 `perchlm/core/chat_modes.py`：`MODE_OPTIONS`/`options_for_mode`/`mode_from_options`；ChatPage 模式下拉与 `web_search/kb/deep_think/project/collab/auto_file` 双向同步，手改任一项变“自定义”。
- 运行摘要/状态：`parse_collab_content` + `STATUS_LABELS` 把原始协作日志拆成最终正文、人话步骤、中文状态；`chat_message_rendering.py` 默认折叠运行详情/思考，支持复制详情。
- 结果与恢复：`render_generated_files` 文件卡；`openfile/openfolder`；失败消息可按“简化任务重试”（关 collab/deep_think 保留原问题）/原样重试。
- 会话栏操作进更多/右键菜单，删除二次确认；验证工具 `tools/ui_information_hierarchy_smoke.py` 与扩展的 `ui_layout_smoke.py`。

## v4.1.1 硬件推荐口径修正（2026-12-22）
- 唯一判定 `perchlm/core/hardware.py::evaluate_model_fit`：按总显存/总内存的区间（权重实际大小 + KV + 1GB 余量，`FIT_PARAMS` 可调）；`recommended_param_range` 从模型卡片同一判定得到顶部/引擎范围；空闲显存仅 `vram_status_hint`。
- 四档：green “推荐 · 流畅运行”；critical 中性色 “可以运行，上下文开大时速度会变慢”；amber “可以运行，速度较慢”；red “不推荐，内存可能不足”。核显走共享内存口径；`dual_model_fit` 双模型合并。
- 实测回写：`FitMeasurementStore`、`parse_llama_memory_log`、`record_llama_measurement`；InferenceScheduler 可选 `--log-file`（LibraryPage 注入），ChatPage 就绪/推理 metrics 后写入；按模型文件/上下文/后端/硬件签名失效回退估算。
- 证据工具：`tools/hardware_fit_validation.py`（矩阵/双模型/真机加载 7B 回写）；单测 `tests/test_hardware_fit_v411.py`。

## v4.1.2 GPU 卸载层数（-ngl）与 OOM 兜底（2026-12-22）
- `hardware.compute_offload_plan`：GGUF `*.block_count` 得真实层数，`evaluate_model_fit` 判等级；green→全量、critical/amber→按显存可容纳比例（`ngl_partial_safe_ratio` 0.85 + `ngl_compute_buffer_gb` 0.6）留余量、red/无独显→0；`manual_ngl` 手动优先。
- `inference.apply_hardware_recommendation(cfg, card, profile=…)` 用计划覆盖档位值；`InferenceLaunchConfig.manual_gpu_layers/offload_backend/offload_plan` 记录生效配置；高级模式 `-ngl` 输入。
- 兜底：`LibraryPage` 就绪轮询（`_begin_offload_watch/_check_offload_ready/_offload_fail`）按 `offload_ladder` 100%→75%→50%→CPU 降层重试，每步独立日志、界面人话提示。
- 双模型：`hardware.dual_offload_plan`（主模型全量优先，子模型 CPU）；`local_team` 子模型固定 `gpu_layers=0`。
- 实测签名：`offload_layers/offload_backend/total_layers` 参与匹配（全量 vs 部分卸载不可互认）；共享内存绿色需实测 ≥ `shared_min_green_tps`。
- 证据工具：`tools/ngl_full_run_validation.py`、`tools/offload_fallback_validation.py`、`tools/dual_offload_validation.py`；单测 `tests/test_offload_ngl_v412.py`。
