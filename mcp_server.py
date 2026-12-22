"""PerchLM MCP Server（stdio，控制台入口）。

供外部 MCP 客户端（Claude Desktop / IDE / 其他 Agent）通过 stdio 调用本机知识库与本地模型。
同一个 ``PerchLM.exe`` 通过 ``--mcp-server`` 参数进入此模式；源码运行时也可直接
``python mcp_server.py`` 或 ``python run.py --mcp-server``。
"""

from __future__ import annotations

import json
import os
import sys
from urllib.request import Request, urlopen

from extensions.kb.manager import KnowledgeBaseManager
from extensions.mcp.client import LocalMcpServer, McpToolSpec, ToolRiskLevel
from extensions.platform_adapter.paths import resolve_platform_paths
from perchlm.core.config import AppConfig, migrate_legacy_home


def _kb_search(kb: KnowledgeBaseManager, args: dict) -> str:
    query = str(args.get("query") or "").strip()
    if not query:
        raise ValueError("query 不能为空")
    try:
        top_k = max(1, min(8, int(args.get("top_k") or 4)))
    except Exception:
        top_k = 4
    hits = kb.search("default", query, top_k=top_k)
    if not hits:
        return "本地知识库没有找到相关资料。"
    lines = ["以下为本地知识库检索结果（KnowledgeBase / BM25）："]
    for i, hit in enumerate(hits, 1):
        chunk = hit.chunk
        lines.append(
            f"[{i}] {os.path.basename(chunk.source_path)} 第{chunk.page}页 · {chunk.heading or '正文'}\n{chunk.text}"
        )
    return "\n\n".join(lines)


def _chat(args: dict) -> str:
    prompt = str(args.get("prompt") or "").strip()
    if not prompt:
        raise ValueError("prompt 不能为空")
    cfg = AppConfig.load()
    endpoint = os.environ.get(
        "PERCHLM_CHAT_ENDPOINT",
        f"http://{cfg.default_host}:{cfg.default_port}/v1",
    ).rstrip("/")
    if not endpoint.endswith("/chat/completions"):
        endpoint += "/chat/completions"
    api_key = os.environ.get("PERCHLM_API_KEY", cfg.api_key)
    payload = {
        "model": "local",
        "stream": False,
        "temperature": float(args.get("temperature", 0.3)),
        "max_tokens": int(args.get("max_tokens", 512)),
        "messages": [
            {
                "role": "system",
                "content": "你是 PerchLM 的本地模型。回答简洁、准确；不确定时明确说明。",
            },
            {"role": "user", "content": prompt},
        ],
    }
    req = Request(
        endpoint,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    with urlopen(req, timeout=180) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="ignore"))
    return str(data["choices"][0]["message"].get("content") or "")


def main() -> None:
    migrate_legacy_home()
    # MCP stdio 线上协议约定 UTF-8；Windows 管道默认可能是 GBK，必须在启动时强制
    try:
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    paths = resolve_platform_paths(use_portable_home=True)
    paths.kb_dir.mkdir(parents=True, exist_ok=True)
    kb = KnowledgeBaseManager(paths.kb_dir / "kb.sqlite")
    server = LocalMcpServer()
    server.register_tool(
        McpToolSpec(
            name="kb_search",
            description="检索 PerchLM 本地知识库，返回相关文档片段与来源。",
            input_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "检索问题或关键词"},
                    "top_k": {"type": "integer", "description": "返回片段数量，1-8，默认 4"},
                },
                "required": ["query"],
            },
            risk_level=ToolRiskLevel.READ_ONLY,
        ),
        lambda args: _kb_search(kb, args),
    )
    server.register_tool(
        McpToolSpec(
            name="chat",
            description="调用 PerchLM 当前正在运行的本地 llama-server，返回模型回答。需要主程序已启动本地模型。",
            input_schema={
                "type": "object",
                "properties": {
                    "prompt": {"type": "string", "description": "发送给本地模型的问题"},
                    "temperature": {"type": "number", "description": "可选，默认 0.3"},
                    "max_tokens": {"type": "integer", "description": "可选，默认 512"},
                },
                "required": ["prompt"],
            },
            risk_level=ToolRiskLevel.READ_ONLY,
        ),
        _chat,
    )
    server.serve_stdio()


if __name__ == "__main__":
    main()
