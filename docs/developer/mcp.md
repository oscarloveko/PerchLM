# MCP 与智能体集成指南

## 1. 客户端模式（连接外部 MCP Server）

`extensions/mcp/client.py` 支持两种传输：

- `stdio`：启动本地子进程，通过 stdin/stdout 读写 JSON-RPC 2.0；Windows 下隐藏控制台，stderr 丢弃避免管道写满，使用后台读线程和调用超时。
- `http`：向配置 URL POST JSON-RPC 2.0，读取 JSON 响应。**这是简化实现，没有实现标准 MCP Streamable HTTP 的会话 ID、SSE、鉴权协商与通知流**；连接公网服务器前请先确认对方协议兼容性。

流程：创建 `McpServerConfig` → `McpRegistry.register_and_start(cfg, confirm_callback)` 完成 `initialize` 与 `tools/list` → 用 `client.call_tool(name, args)` 调用。主程序“扩展中心 → MCP”页提供配置、启动/停止、工具调用和获取审计记录的入口。

## 2. 风险分级安全策略

- 服务器在工具定义里显式给出 `risk_level` 时按其分级（本项目的扩展字段）。
- 否则使用标准 MCP `annotations`：`readOnlyHint=true` 且 `destructiveHint` 不为真 → `read_only`；其余（包括没有 annotations 的工具）一律 `write_exec`。
- `write_exec` 工具调用前必须经 `confirm_callback` 明确同意，否则返回 `MCP_CONFIRM_DENIED` 并记入审计。没有回调也视为拒绝。
- 服务端工具清单同时输出 `annotations`，便于其他标准 MCP 客户端识别只读工具。

## 3. 暴露 PerchLM 为 MCP Server

- 源码：`python mcp_server.py` 或 `python run.py --mcp-server`；打包后：`PerchLM.exe --mcp-server`。主程序 exe 是**窗口子系统**：双击时完全不创建控制台，不会闪黑框；MCP 客户端通过 stdin/stdout 管道启动时，窗口 EXE 仍能拿到管道流（已实测 stdin/stdout 管道可用），因此同一个 exe 的 `--mcp-server` 模式能正常提供 stdio 服务。若外部客户端用终端手工运行 `PerchLM.exe --mcp-server` 且没有重定向 stdio，则不会得到可用协议流。
- 内置工具：
  - `kb_search(query, top_k?)`：查询 `~/.perchlm/kb/kb.sqlite` 中 `default` 知识库，返回带文件/页码的文本结果。
  - `chat(prompt, temperature?, max_tokens?)`：调用主程序当前运行的本地 llama-server；主程序未启动模型时返回错误。
- 协议实现：`initialize` 返回 protocolVersion/capabilities/serverInfo；`tools/call` 返回标准 `content: [{"type":"text","text":...}]`。
- 在“扩展中心 → MCP”点“添加本机 MCP 服务”会自动登记 `PerchLM.exe --mcp-server`（或源码模式 `mcp_server.py`）；也可以配置到外部 MCP 客户端。外部客户端兼容性待实测。
- 该服务端进程与主程序分别使用同一个 SQLite 知识库文件；SQLite 每次操作独立连接并关闭，适合并发只读查询。

## 4. 智能体多步循环（`extensions/agent/loop.py`）

- 默认上限 8 步（主程序 UI 可调 1–12，默认 6），支持 `abort()` 与 `on_step` 实时回调。
- 工具返回超过 `max_observation_chars`（默认 2000 字符）自动截断；工具失败自动重试 1 次，仍失败则把真实错误反馈给模型。
- 模型抛错、返回非字典格式、`tool_call` 缺少名称会被捕获并返回 `stopped_reason="error"`，不会让循环崩溃。
- 同一个 `(工具名, 参数)` 重复调用会被检测：如果之前成功，停止并直接展示真实的工具结果（`repeated_tool_call`）；如果之前失败，停止并展示错误，避免小模型原地打转。
- 主程序 `perchlm/core/tool_agent.py` 额外提供 JSON 文本规划协议；只自动调用只读 MCP 工具和已启用插件工具。`LocalAgentModel` 会把照抄的占位回答替换成最近一次真实工具结果。
- `extensions/agent/loop.py` 本身不依赖模型供应商；真实模型是否遵循协议取决于模型能力，主程序中的智能体仍是实验功能。
