# 插件开发指南（Plugin API v1.0）

## 1. 插件目录规范

```text
my-plugin/
├── manifest.json   # 元数据、api_version、权限声明、工具 schema、可选签名摘要
├── main.py         # 必须暴露 register(ctx) 入口函数
└── README.md
```

## 2. manifest.json 字段

- `id`：插件唯一标识，只允许小写字母、数字、下划线（1–64 字符）；不得以 `_` 开头。非法 ID、入口路径越界会被拒绝。
- `name` / `version`：显示名与版本。
- `api_version`：当前只接受 `"1.0"`，不匹配会被拒绝。
- `entry`：入口文件，默认 `"main.py"`；必须是插件目录内文件。
- `permissions`：支持 `network`、`filesystem`、`model`、`ui`。**权限检查只发生在宿主提供的 `PluginContext` API 上**；插件是直接在主进程执行的 Python 代码，可以直接使用标准库访问网络/文件，因此这不是系统级沙箱。只安装可信插件。
- `signature_sha256`（可选）：入口文件 SHA256 摘要；宿主在提供该字段或开启强制签名校验时核验。当前没有非对称签名/发布者证书机制。安装 ZIP 时会拒绝 Zip Slip、绝对路径、路径穿越，并限制解压总量（200 MB）。

## 3. 上下文 API（`ctx`）

- `ctx.register_tool(name, schema, handler, required_permission=None)`：注册供模型/插件测试页调用的工具；`required_permission` 在调用时检查。
- `ctx.register_prompt_template(title, content)`：保存提示词模板；主程序当前**不会**自动把模板注入对话页。
- `ctx.get_model_client()`：需要 `model` 权限；主程序当前构造 `PluginManager` 时没有注入模型客户端工厂，因此实际会返回 `None`。需要模型能力的插件应通过自己的接口或等待后续宿主注入。
- `ctx.log(message)`：写入插件可观测日志。

权限声明与安装确认只表达宿主暴露的接口约定，不阻止插件直接 import 标准库执行任意操作。主程序在插件页明确给出了该提示。

## 4. 生命周期与故障隔离

- 安装（目录/ZIP）→ 不执行插件代码；启用时才调用 `register(ctx)`。
- 启用状态写入 `plugins/_plugin_state.json`；下次启动由宿主调用 `restore_enabled_plugins()` 恢复。
- 加载或工具调用时抛出未捕获异常会被宿主捕获并自动禁用该插件，记录 `PLUGIN_RUNTIME_ERROR`；示例计算器会自行捕获非法表达式并返回错误字典，避免用户输错就禁用。
- 插件的 `register_tool` 名称在插件之间不做全局命名空间隔离；智能体调用时会加上 `plugin__{plugin_id}__{tool}` 前缀。
- 计算器示例工具：`calc_eval({"expression": "(12+8)*3"})`，限制表达式长度 200、指数绝对值 100，结果必须是有限数。
