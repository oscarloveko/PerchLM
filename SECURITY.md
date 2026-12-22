# 安全说明

## 报告问题

发现安全问题时，优先使用 GitHub 的 **Private vulnerability reporting**（仓库 Security 标签页 → Report a vulnerability）；
如果暂时收不到，可以开一个不含利用细节的 issue，说明「已通过私下渠道发送细节」。

请尽量包含：版本号（`perchlm/core/config.py:APP_VERSION` 或界面标题）、复现步骤、影响范围、你的环境（Windows 版本 / 显卡 / 后端）。

## 设计边界（不是操作系统级沙箱）

PerchLM 的 Agent 会在本机以**当前 Windows 账户权限**执行受限 Python 脚本。以下是已经做了的约束：

- **import 白名单 + AST 检查**：禁止 `eval` / `exec` / 动态导入 / 子进程；数据脚本允许白名单内的相对路径文件读写。
- **Job Object**：约束进程生命周期，不提供 CPU / 内存 / 文件系统隔离。
- **暂存区**：所有写入先落到 `~/.perchlm/runs/<run_id>/staging/`，验收通过才提交到正式目录；未通过时正式目录零修改。
- **本地 API**：强制 Host / Origin 校验与 Bearer 鉴权，避免网页跨域调用本机服务。
- **配置密钥**：使用 Windows DPAPI 绑定当前用户加密。

以下是**已知未解决**的点，请不要把它们当成安全保证：

- **AppContainer 未实现**：暂存区不是文件系统级沙箱，被允许的脚本仍可读取当前账户可访问的文件。
- **`llama-server --api-key` 出现在进程命令行**：同机其它进程理论上可读取；彻底解决需要本地代理包装层。
- **插件在主进程内运行**：插件被视为可信代码，安装不可信插件等于授予同等权限。
- **MCP 为简化 JSON-RPC 实现**：不要连不可信 MCP 服务。
- **exe 未代码签名**：无法证明二进制来源，请只从本仓库 Releases 下载，并核对 `SHA256SUMS.txt`。

## 支持的版本

安全修复只针对最新发布版本；旧版本请升级后再报告。
