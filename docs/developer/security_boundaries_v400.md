# ADR：v4.0.0 安全边界（如实标注已实现/未实现）

## 背景
联网内容 → 模型生成脚本 → 自动运行是一条完整的注入到执行链。旧版"静态黑名单 + 只监听 127.0.0.1"给人的安全感大于实际保护。本 ADR 按成本收益分阶段收紧，并明确哪些不是沙箱。

## 已实现

1. **import 白名单（AST）**：`perchlm/core/security_containment.py:check_import_whitelist` 解析 AST，只允许标准库安全子集（json/csv/math/pathlib/re/datetime/collections 等）与受限内置函数；`getattr/importlib/eval/exec/open` 等默认阻止。超出白名单的脚本不自动执行，记录 `pending_confirmations`（脚本 SHA256 + diff + 原因），UI 需展示并让用户确认。**不是黑名单查调用**。
2. **Job Object containment（Windows）**：`JobObjectGuard` 使用 `CreateJobObjectW` + `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` + `ActiveProcessLimit=1` + CPU/内存/墙钟上限；超时/异常可靠终止，禁止子进程。Linux 降级为超时+普通进程（当前只要求 Windows）。
3. **暂存区运行**：`perchlm/core/staging.py` 把脚本 cwd 指向 `~/.perchlm/runs/<run_id>/staging`，写入先落暂存区，验收通过才提交契约内文件；incomplete 时正式工作区递归哈希不变。脚本自身新增/修改文件由 Ledger diff 捕获。
4. **本地 API 校验**：`validate_local_request` 校验 Host 白名单（127.0.0.1/localhost/::1）、Origin 与强制 Bearer api_key（常量时间比较），防 DNS rebinding / CSRF。
5. **短生命周期 token**：`ShortLivedToken` 每次启动随机生成、带 TTL、可轮换；持久配置密钥可用 Windows DPAPI 加密（`dpapi_protect/unprotect`）。
6. **MCP / 插件信任标注**：`McpTrustRecord` 记录命令+参数 SHA256、环境变量白名单、输出大小上限与超时；进程内插件标注 `full_trust_no_sandbox`，UI 文案明确"声明的权限不是系统沙箱"。
7. **安全告知**：UI 明示"脚本以当前 Windows 账户权限运行，暂存区不是操作系统级沙箱"。

## 未实现 / 残留风险（不宣传为已完成）

- **AppContainer / 受限令牌**：未默认启用。Python DLL、临时目录、用户目录 ACL 逐项放行在普通用户机器上兼容性风险高；待有真实用户量与远程诊断能力后评估。本 ADR 即评估记录。
- **llama-server 命令行 key**：`--api-key` 仍会出现在进程命令行，本机其他进程可读。DPAPI 只能保护 config.json，保护不了命令行参数。短生命周期 token 缩短可利用窗口，但**彻底解决需要本地代理包装层**（把 key 只放在包装进程内，llama-server 只绑定 127.0.0.1 且由代理转发并校验）。当前版本未实现该代理，属于已知残留风险；不要让不可信本机进程访问该端点。
- **绝对路径写入**：暂存区是结构性隔离（cwd + 提交白名单），不是 OS 级文件系统沙箱；恶意脚本用绝对路径仍可写到当前账户可访问的位置。import 白名单 + Job Object + 用户确认降低概率，但不能给出硬保证。
- **Windows Sandbox**：依赖专业版且启动慢，不作为默认路径。

## 验证证据
- `tests/test_v400_platform.py::TestSecurityContainment`：白名单 AST、Job Object 超时、Host/Origin/鉴权、短时 token、DPAPI、MCP 命令哈希。
- `tools/real_model_eval.py --fake`：注入文本/自造引用/脚本额外写文件/子模型超时 5 个故障场景，false completed = 0、意外文件变更 = 0。
