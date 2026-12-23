# PerchLM（栖木）

**Windows 本地模型工作台**：把「下载模型 → 判断这台电脑能不能跑 → 聊天或让它干活 → 产出文件并自证做完」塞进一个本地桌面程序。模型、对话、产出文件全部留在本机，**无账号、无遥测、离线可用**。

> 当前版本 **v4.2.4** · Windows 10/11 · Python + PySide6/Qt · 内置 llama.cpp（Vulkan 后端）
>
> 最新更新（v4.2.4，2026-12-23）：失败卡重试 / 运行详情清洗 / 抽屉裁切 / 文件卡恢复等修复，详见 [CHANGELOG.md](CHANGELOG.md) 与 [CHANGES_v4.2.4.md](CHANGES_v4.2.4.md)。
>
> 产品介绍页：<https://oscarloveko.github.io/PerchLM/>

![对话页（默认简洁视图）](docs/images/02_chat_success_simple.png)

---

## 为什么做她

本地跑模型从来不缺「能启动」，缺的是**可信**：

- 到底能跑多大模型？——给区间估算和四档人话结论，而不是一个漂移的数字。
- 显卡到底吃满没？——按模型真实层数决定 `-ngl`，能全量就全量，OOM 自动降层。
- AI 说「我做完了」到底做没做？——契约 + 暂存区 + 验收，没通过就**不改动正式目录**。

## 功能

| 模块 | 说明 |
|---|---|
| 模型市场 / 模型库 | 内置目录 + 联网搜索 GGUF（HuggingFace / hf-mirror，结果并入本地缓存）+ 自定义直链；本地 GGUF 扫描、增量索引、收藏、标签、补全、导出离线包；GGUF 量化页 |
| 硬件参谋 | CPU / 内存 / 多显卡 / 显存 / 驱动 / 后端 / 磁盘检测；四档推荐 + 判定依据 tooltip |
| GPU 卸载 | 读 GGUF 真实层数，全量优先；装不下按比例留余量；OOM 阶梯降层（100%→75%→50%→CPU）并人话提示 |
| 对话 | 单模型 / 双模型并排 / 双模型协作；模式下拉（日常问答 / 联网查资料 / 生成文件 / 自定义）与高级开关双向同步；**Markdown 渲染**（标题/加粗/列表/代码块/引用） |
| 消息呈现 | 人话步骤条、思考默认折叠、来源可点击、文件结果卡（打开文件 / 所在文件夹）、失败两种重试；用户/助手消息样式区分；不暴露内部路径与英文状态码 |
| 项目 Agent | Contract v1 + 产物台账 + 暂存区 + 验收报告；未通过时正式工作区零改动；Word / PPT / 代码等真实产出 |
| 扩展 | 插件、MCP（简化 JSON-RPC）、智能体（实验）；本地 OpenAI 兼容 `/v1` 接口 |
| 界面 | v4.2 起全站统一 UI Kit（深炭灰底 + 墨绿强调 + 卡片分组）；简洁模式 / 高级设置抽屉；232px 导航、224px 会话栏、312px 抽屉 |
| 其它 | 实时监控曲线、多会话、导出 MD/TXT、备份/导入、删除二次确认 |

<p align="center">
  <img src="docs/images/01_market.png" width="49%" alt="模型市场：筛选条 + 模型卡（含描述与硬件判断）">
  <img src="docs/images/03_chat_failure.png" width="49%" alt="失败时的原因与重试">
</p>

## 快速开始

### 方式一：直接用打包版（推荐）

1. 到 [Releases](../../releases) 下载 `PerchLM.exe`。
2. 双击运行。首次启动请确认「系统与代理设置 → 默认模型保存根目录」。
3. 在「模型市场」下载一个 GGUF 模型（例如 Qwen2.5-7B-Instruct Q4_K_M），到「本地模型库」一键启动推理服务。
4. 回到「对话与双模型对比」开始聊天。

> exe 未做代码签名，首次运行 Windows SmartScreen 可能提示；选择「更多信息 → 仍要运行」。

### 方式二：从源码运行

```bash
pip install -r requirements.txt
python run.py
```

源码运行需要自己准备 llama.cpp 运行时，放到 `vendor/`（仓库不收录二进制，见 `.gitignore`）：

```text
vendor/llama-server.exe
vendor/llama-quantize.exe
以及同目录的 *.dll
```

官方构建可从 [llama.cpp Releases](https://github.com/ggml-org/llama.cpp/releases) 获取（Windows Vulkan 包），或者用 `build_exe.ps1` / `python -m PyInstaller --noconfirm --clean PerchLM.spec` 自行打包。

## 本机实测数据

测试环境：Windows 笔记本，RTX 5070 Laptop GPU（报告总显存 **7.96 GB**，驱动 592.27），系统内存 31.64 GB，内置 llama.cpp（Vulkan）；模型 **Qwen2.5-7B-Instruct Q4_K_M**，4096 上下文。

| 项目 | 结果 | 证据 |
|---|---|---|
| 全量卸载层数 | **28 / 28**（`offloaded 28/29 layers to GPU`） | [日志](docs/validation/full_offload_7b_128tok.log) |
| 生成速度（128 tokens） | **36.39 / 39.99 tok/s** | 同上 |
| 实测显存占用 | **4.32 GB**（模型 4025 + KV 216 + 计算 186 MiB） | 同上 |
| 显存不足自动降层 | 28 层真实 OOM → 自动降 21 层启动成功 | [首次失败](docs/validation/oom_first_attempt.log) / [降层成功](docs/validation/oom_retry_ngl21.log) |
| 双模型 7B + 1.5B | 主模型 28 层全量、子模型 CPU（`-ngl 0`） | [日志](docs/validation/dual_model_budget.log) |
| 自动化测试 | **292 项通过**（`python -m unittest discover -s tests`） | `tests/` |
| 逐页 UI 功能检查 | 32/33 通过（未测＝插件启停，本机 0 插件） | `docs/development/UI_KIT_MERGE_REPORT.md` |
| 长文报告定向题 L03 ×3 | 3/3 completed，false_completed=0，意外文件变更=0 | [摘要](docs/validation/L03_real_summary.md) |

> 这些数字只代表上面那一台机器 + 那两个模型 + 4096 上下文 + Vulkan 后端。换显卡、驱动、模型家族、量化或上下文长度，速度都会变。

<p align="center">
  <img src="docs/images/04_chat_advanced.png" width="49%" alt="高级模式（Kit 高级设置抽屉）">
  <img src="docs/images/06_monitor.png" width="49%" alt="实时监控">
</p>

## 已知限制（请先读）

自动测试全绿 ≠ 她一定对。测试只能证明「代码按预期执行」，不能证明「真实用户路径没问题」。本项目就发生过：v4.1.2 之前 8GB 显卡被硬编码成 `-ngl 20`（28 层里 8 层留 CPU），判定却显示绿色「流畅运行」，实测 1.7 tok/s——而当时测试也是全绿的。

- **验证范围窄**：主要在 1 台笔记本、Qwen2.5-7B / 1.5B 上验证；其它模型家族、3–4B、14B+、真实 MoE、其它量化未逐一真机跑。
- **后端单一**：只实测 Vulkan；CUDA 版 llama.cpp 的层数与速度未验证。
- **核显未实机**：共享内存档按系统内存口径实现并单测，未在真实核显机器跑。
- **UI 端到端未跑全**：真实模型对话/停止、真实下载、联网搜索、插件启停、量化全流程未逐条实测。v4.2.2 的 7 项验收修复里，模型切换用注入的假 switcher 验证回调与持久化，没有真的拉起 llama-server。
- **模型市场不是实时更新**：内置目录随版本走；联网搜索需要手动点放大镜或搜索框回车（首次启动且缓存无联网条目时自动拉一次）；右上角刷新按钮只重存本地缓存、不联网。
- **消息正文仍是 `QTextBrowser`**：流式 token 追加依赖其 document；Kit 的步骤条/文件卡/失败卡是消息区下方结果栏的真控件，不是气泡内嵌。
- **分辨率**：1280×720 / 1920×1080 / 2560×1440 布局检查通过；838×471 超小窗仍有轻微横向滚动；125% / 150% DPI 未截图验证。本机 1280×720 逻辑尺寸被最小高度钳成 1280×840。
- **OOM 兜底范围**：只覆盖启动阶段失败；启动成功、生成中途 OOM 不热降层。
- **知识库**为 BM25 关键词检索，非向量检索；**MCP** 为简化 JSON-RPC；**插件**在主进程内按可信代码运行。
- **安全边界**：暂存区不是操作系统沙箱（AppContainer 未实现）；`llama-server --api-key` 会出现在进程命令行。
- **跨平台**：仅交付 Windows；macOS / Linux 只能源码尝试。
- **升级迁移**：跨版本配置迁移与旧会话兼容未做全路径回归。

逐条证据与未测项说明见 [docs/validation/](docs/validation/)，v4.2.2 实机验收记录见 [docs/development/RELEASE_v4.2.2_EXE_VERIFY.md](docs/development/RELEASE_v4.2.2_EXE_VERIFY.md)。

## 目录结构

```text
perchlm/            # 主程序：core（引擎/执行/安全）、ui（页面与渲染）
tests/              # 292 项回归测试
tools/              # 发布门、评测运行器、验证与截图脚本
docs/               # 用户文档、开发者 ADR、验证报告、截图
eval_cases/         # 分层机器可判题集
licenses/           # 第三方许可证全文
PerchLM.spec        # PyInstaller 配置
run.py              # 入口
mcp_server.py       # MCP 模式入口
```

## 开发与验证

```bash
python -m unittest discover -s tests          # 单元测试（292）
python tools/fake_gateway_acceptance.py       # fake OpenAI 网关 13 项
python tools/release_gate.py --with-ui        # 发布门（单测 + fake + 故障注入 + UI 布局/滚动）
python tools/ui_redesign_verification.py out  # 逐页 UI 功能检查（32/33，插件启停未测）
python tools/ui_layout_smoke.py               # 三档分辨率布局冒烟
python tools/github_screenshots.py out        # 生成界面截图
```

真实评测（需要本机模型与显存）见 `tools/real_model_eval.py`、`tools/ngl_full_run_validation.py`、`tools/offload_fallback_validation.py`、`tools/dual_offload_validation.py`。

## 安全

- 本地 API 强制 Host/Origin 校验 + Bearer 鉴权；配置里的 key 使用 Windows DPAPI 保护。
- Agent 脚本执行有 AST 白名单与 Job Object 限制，但**不是**文件系统级沙箱。
- 所有产物先写入 `~/.perchlm/runs/<run_id>/staging/`，验收通过才提交。
- 发现问题请开 issue（见 [SECURITY.md](SECURITY.md)）。

## 许可

- 应用代码：[MIT](LICENSE)
- 第三方组件（Qt/PySide6 LGPL-3.0、llama.cpp MIT 等）见 [licenses/](licenses/) 与 [licenses/README.md](licenses/README.md)
- 发布二进制时随版本提供本仓库源码，以满足 LGPL 的重链接要求。
- 模型权重不随程序分发，各模型许可与使用限制由模型提供方决定。
