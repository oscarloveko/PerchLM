"""模块 2：MCP 客户端（stdio / HTTP）、本地 MCP 服务端（stdio）与服务器注册表。"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, List, Optional
from urllib.request import Request, urlopen

from extensions.common import CapabilityState, ErrorCode


class ToolRiskLevel(str, Enum):
    READ_ONLY = "read_only"      # 只读类：自动执行
    WRITE_OR_EXEC = "write_exec" # 写操作/命令执行类：必须用户确认


@dataclass
class McpToolSpec:
    name: str
    description: str
    input_schema: Dict[str, Any]
    risk_level: ToolRiskLevel = ToolRiskLevel.READ_ONLY

    def to_openai_function(self) -> Dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.input_schema,
            },
        }


@dataclass
class McpServerConfig:
    server_id: str
    name: str
    transport: str  # "stdio" | "http"
    command: List[str] = field(default_factory=list)
    url: str = ""
    env: Dict[str, str] = field(default_factory=dict)
    enabled: bool = True
    timeout_sec: float = 15.0


@dataclass
class ToolCallAudit:
    timestamp: float
    server_id: str
    tool_name: str
    arguments: Dict[str, Any]
    result: Any
    duration_ms: float
    ok: bool
    error: str = ""


def _hidden_process_kwargs() -> Dict[str, Any]:
    """Windows 下隐藏 MCP 子进程的控制台窗口。"""
    if sys.platform == "win32":
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = subprocess.SW_HIDE
        return {
            "creationflags": subprocess.CREATE_NO_WINDOW,
            "startupinfo": startupinfo,
        }
    return {}


def _infer_tool_risk_level(tool: Dict[str, Any]) -> ToolRiskLevel:
    """推导工具风险等级。

    服务器可以通过自定义 risk_level 明确标注；否则优先使用 MCP 标准
    annotations（readOnlyHint/destructiveHint）。两者都没有时按高风险处理，
    要求用户确认，避免把未知写操作当只读工具自动执行。
    """
    raw = str(tool.get("risk_level") or "").strip()
    if raw in {level.value for level in ToolRiskLevel}:
        return ToolRiskLevel(raw)
    annotations = tool.get("annotations")
    if isinstance(annotations, dict):
        read_only = annotations.get("readOnlyHint")
        destructive = annotations.get("destructiveHint")
        if read_only is True and destructive is not True:
            return ToolRiskLevel.READ_ONLY
    return ToolRiskLevel.WRITE_OR_EXEC


class McpClient:
    """MCP 客户端：支持 stdio 子进程与 HTTP JSON-RPC 2.0，内置风险分级确认与调用审计日志。"""

    def __init__(
        self,
        config: McpServerConfig,
        confirm_callback: Optional[Callable[[str, Dict[str, Any]], bool]] = None,
    ) -> None:
        self.config = config
        self.confirm_callback = confirm_callback
        self.state = CapabilityState(name=f"mcp:{config.server_id}", enabled=config.enabled)
        self._proc: Optional[subprocess.Popen] = None
        self._reader_queue: Optional["queue.Queue[Optional[str]]"] = None
        self._req_id = 0
        self.tools: Dict[str, McpToolSpec] = {}
        self.audits: List[ToolCallAudit] = []

    def connect(self) -> List[McpToolSpec]:
        if not self.state.enabled:
            return []
        try:
            if self.config.transport == "stdio":
                if not self.config.command:
                    raise ValueError("stdio MCP Server 未配置启动命令")
                self._proc = subprocess.Popen(
                    self.config.command,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    # 不读取 stderr 就必须丢弃，否则服务端日志写满管道后会阻塞
                    stderr=subprocess.DEVNULL,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    env={
                        **os.environ,
                        **self.config.env,
                        # MCP stdio 线上协议约定 UTF-8；避免 Windows 默认 GBK 损坏中文
                        "PYTHONIOENCODING": self.config.env.get("PYTHONIOENCODING", "utf-8"),
                    },
                    **_hidden_process_kwargs(),
                )
                self._reader_queue = queue.Queue()
                threading.Thread(
                    target=self._pump_stdout,
                    name=f"mcp-reader-{self.config.server_id}",
                    daemon=True,
                ).start()

            # 1. 握手 initialize
            self._rpc("initialize", {"clientInfo": {"name": "PerchLM", "version": "1.0.0"}})
            if self.config.transport == "stdio":
                self._notify("notifications/initialized", {})
            # 2. 拉取工具清单 tools/list
            resp = self._rpc("tools/list", {})
            self.tools.clear()
            for t in resp.get("tools", []):
                if not isinstance(t, dict) or not t.get("name"):
                    continue
                spec = McpToolSpec(
                    name=str(t["name"]),
                    description=str(t.get("description", "")),
                    input_schema=t.get("inputSchema", {"type": "object", "properties": {}}),
                    risk_level=_infer_tool_risk_level(t),
                )
                self.tools[spec.name] = spec
            self.state.record("INFO", ErrorCode.OK, f"已连接并加载 {len(self.tools)} 个工具")
            return list(self.tools.values())
        except Exception:
            self.close()
            raise

    def _pump_stdout(self) -> None:
        proc = self._proc
        out_queue = self._reader_queue
        if proc is None or proc.stdout is None or out_queue is None:
            return
        try:
            for line in proc.stdout:
                out_queue.put(line)
        except Exception:
            pass
        finally:
            out_queue.put(None)

    def _read_response(self, expected_id: int) -> Dict[str, Any]:
        if self._reader_queue is None:
            raise RuntimeError("MCP stdio 进程未连接")
        deadline = time.monotonic() + max(0.1, float(self.config.timeout_sec))
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"MCP 服务端在 {self.config.timeout_sec:.1f}s 内未响应")
            try:
                item = self._reader_queue.get(timeout=remaining)
            except queue.Empty as exc:
                raise TimeoutError(f"MCP 服务端在 {self.config.timeout_sec:.1f}s 内未响应") from exc
            if item is None:
                raise RuntimeError("MCP stdio 服务端提前关闭")
            try:
                data = json.loads(item)
            except Exception:
                continue
            if not isinstance(data, dict):
                continue
            # 忽略通知、日志以及过期响应，只取当前请求 id
            if data.get("id") != expected_id:
                continue
            if data.get("error"):
                raise RuntimeError(str(data["error"]))
            return data.get("result", {})

    def call_tool(self, tool_name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        t0 = time.monotonic()
        spec = self.tools.get(tool_name)
        if not spec:
            return {"ok": False, "error": f"未知工具：{tool_name}"}

        # 风险分级确认：写操作/命令执行类必须用户确认
        if spec.risk_level == ToolRiskLevel.WRITE_OR_EXEC:
            approved = bool(self.confirm_callback and self.confirm_callback(tool_name, arguments))
            if not approved:
                err = f"工具 {tool_name} 属于高风险操作，用户未授权，已拒绝执行。"
                self.state.record("WARN", ErrorCode.MCP_CONFIRM_DENIED, err)
                self.audits.append(
                    ToolCallAudit(time.time(), self.config.server_id, tool_name, arguments, None, 0.0, False, err)
                )
                return {"ok": False, "code": ErrorCode.MCP_CONFIRM_DENIED.value, "error": err}

        try:
            res = self._rpc("tools/call", {"name": tool_name, "arguments": arguments})
            ms = round((time.monotonic() - t0) * 1000.0, 2)
            self.audits.append(
                ToolCallAudit(time.time(), self.config.server_id, tool_name, arguments, res, ms, True)
            )
            return {"ok": True, "result": res, "duration_ms": ms}
        except Exception as exc:
            ms = round((time.monotonic() - t0) * 1000.0, 2)
            self.state.record("ERROR", ErrorCode.MCP_CONNECT_FAILED, str(exc))
            self.audits.append(
                ToolCallAudit(time.time(), self.config.server_id, tool_name, arguments, None, ms, False, str(exc))
            )
            return {"ok": False, "error": str(exc), "duration_ms": ms}

    def close(self) -> None:
        proc = self._proc
        if proc:
            try:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=3)
                    except Exception:
                        proc.kill()
                        try:
                            proc.wait(timeout=2)
                        except Exception:
                            pass
            finally:
                for stream in (proc.stdin, proc.stdout, proc.stderr):
                    if stream is not None:
                        try:
                            stream.close()
                        except Exception:
                            pass
        self._proc = None
        self._reader_queue = None

    def _rpc(self, method: str, params: Dict[str, Any]) -> Dict[str, Any]:
        self._req_id += 1
        payload = {"jsonrpc": "2.0", "id": self._req_id, "method": method, "params": params}
        if self.config.transport == "stdio":
            if not self._proc or not self._proc.stdin:
                raise RuntimeError("MCP stdio 进程未连接")
            self._proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
            self._proc.stdin.flush()
            return self._read_response(self._req_id)
        req = Request(
            self.config.url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(req, timeout=self.config.timeout_sec) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if "error" in data and data["error"]:
            raise RuntimeError(str(data["error"]))
        return data.get("result", {})

    def _notify(self, method: str, params: Dict[str, Any]) -> None:
        if self.config.transport != "stdio" or not self._proc or not self._proc.stdin:
            return
        payload = {"jsonrpc": "2.0", "method": method, "params": params}
        self._proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
        self._proc.stdin.flush()


class LocalMcpServer:
    """将 PerchLM 本地能力（chat / kb_search 等）封装为标准 stdio MCP Server。"""

    def __init__(self) -> None:
        self._tools: Dict[str, tuple[McpToolSpec, Callable[[Dict[str, Any]], Any]]] = {}

    def register_tool(self, spec: McpToolSpec, handler: Callable[[Dict[str, Any]], Any]) -> None:
        self._tools[spec.name] = (spec, handler)

    def handle_request(self, req: Dict[str, Any]) -> Dict[str, Any]:
        rid = req.get("id")
        method = req.get("method", "")
        params = req.get("params", {}) or {}
        try:
            if method == "initialize":
                return {
                    "jsonrpc": "2.0",
                    "id": rid,
                    "result": {
                        "protocolVersion": str(params.get("protocolVersion") or "2024-11-05"),
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "PerchLM-MCP", "version": "1.0"},
                    },
                }
            if method == "tools/list":
                return {
                    "jsonrpc": "2.0",
                    "id": rid,
                    "result": {
                        "tools": [
                            {
                                "name": s.name,
                                "description": s.description,
                                "inputSchema": s.input_schema,
                                "risk_level": s.risk_level.value,
                                "annotations": {
                                    "readOnlyHint": s.risk_level == ToolRiskLevel.READ_ONLY,
                                    "destructiveHint": s.risk_level != ToolRiskLevel.READ_ONLY,
                                },
                            }
                            for s, _ in self._tools.values()
                        ]
                    },
                }
            if method == "tools/call":
                name = params.get("name", "")
                args = params.get("arguments", {}) or {}
                if name not in self._tools:
                    raise ValueError(f"工具不存在：{name}")
                _, handler = self._tools[name]
                out = handler(args)
                # 标准 MCP tools/call 结果包含 content 文本块，便于外部 MCP 客户端消费
                if isinstance(out, str):
                    text = out
                else:
                    text = json.dumps(out, ensure_ascii=False, default=str)
                return {
                    "jsonrpc": "2.0",
                    "id": rid,
                    "result": {"content": [{"type": "text", "text": text}], "isError": False},
                }
            raise ValueError(f"不支持的方法：{method}")
        except Exception as exc:
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32000, "message": str(exc)}}

    def serve_stdio(self) -> None:
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
            except Exception:
                continue
            if not isinstance(req, dict):
                continue
            resp = self.handle_request(req)
            if req.get("id") is None:
                # JSON-RPC 通知不返回响应
                continue
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()


class McpRegistry:
    """MCP Server 配置注册与启停管理。"""

    def __init__(self) -> None:
        self.clients: Dict[str, McpClient] = {}

    def register_and_start(
        self,
        cfg: McpServerConfig,
        confirm_callback: Optional[Callable[[str, Dict[str, Any]], bool]] = None,
    ) -> List[McpToolSpec]:
        old = self.clients.pop(cfg.server_id, None)
        if old is not None:
            old.close()
        client = McpClient(cfg, confirm_callback=confirm_callback)
        try:
            tools = client.connect()
        except Exception:
            client.close()
            raise
        self.clients[cfg.server_id] = client
        return tools

    def stop(self, server_id: str) -> bool:
        client = self.clients.pop(server_id, None)
        if client is None:
            return False
        client.close()
        return True

    def all_openai_tools(self) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for c in self.clients.values():
            for t in c.tools.values():
                out.append(t.to_openai_function())
        return out

    def stop_all(self) -> None:
        for c in list(self.clients.values()):
            c.close()
        self.clients.clear()
