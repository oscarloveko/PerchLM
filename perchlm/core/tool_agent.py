"""多步智能体宿主：把知识库、插件工具和只读 MCP 工具接到本地模型。

说明：这是“实验性”智能体。它使用本地模型的文本规划能力（要求模型输出 JSON），
只自动调用只读 MCP 工具与已启用插件工具；写操作/命令执行类 MCP 工具必须在 MCP
页面手动确认调用。模型不符合 JSON 格式时会退回普通回答，不会编造工具结果。
"""

from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from extensions.agent.loop import AGENT_SYSTEM_PROMPT, AgentLoop
from extensions.common import ErrorCode
from extensions.mcp.client import ToolRiskLevel
from perchlm.core.extension_center import ExtensionCenter
from perchlm.core.subagents import SubagentManager


@dataclass
class AgentTool:
    name: str
    description: str
    parameters: Dict[str, Any]
    handler: Callable[[Dict[str, Any]], Dict[str, Any]]


# llama.cpp server（以及兼容 OpenAI 的推理服务）会把 response_format.json_schema
# 编译成 grammar 做受限解码，从采样层保证输出是合法的“智能体一步”JSON。
AGENT_STEP_RESPONSE_FORMAT: Dict[str, Any] = {
    "type": "json_schema",
    "json_schema": {
        "name": "perchlm_agent_step",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "thought": {"type": "string"},
                "content": {"type": "string"},
                "tool_call": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string"},
                        "arguments": {"type": "object"},
                    },
                    "required": ["name", "arguments"],
                    "additionalProperties": False,
                },
            },
            "additionalProperties": False,
        },
    },
}


def _kb_search_tool(center: ExtensionCenter) -> AgentTool:
    def _handler(args: Dict[str, Any]) -> Dict[str, Any]:
        query = str(args.get("query") or "").strip()
        if not query:
            return {"ok": False, "error": "query 不能为空"}
        hits = center.kb_search(query, top_k=4)
        if not hits:
            return {"ok": True, "result": "本地知识库没有找到相关资料。"}
        lines: List[str] = []
        for i, hit in enumerate(hits, 1):
            chunk = hit.chunk
            lines.append(
                f"[{i}] {Path(chunk.source_path).name} 第{chunk.page}页：{chunk.text}"
            )
        return {"ok": True, "result": "\n\n".join(lines)}

    return AgentTool(
        name="kb_search",
        description="检索本地知识库（BM25），返回与查询最相关的文档片段与来源。",
        parameters={
            "type": "object",
            "properties": {"query": {"type": "string", "description": "检索问题或关键词"}},
            "required": ["query"],
        },
        handler=_handler,
    )


def build_agent_tools(
    center: Optional[ExtensionCenter],
    *,
    web_search_handler: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None,
) -> List[AgentTool]:
    tools: List[AgentTool] = []
    if center is not None:
        tools.append(_kb_search_tool(center))
    if web_search_handler is not None:
        tools.append(
            AgentTool(
                name="web_search",
                description=(
                    "联网搜索外部事实或实时信息（天气、新闻、价格、赛事等）。"
                    "只使用返回结果作答并引用编号；没有结果就明确说没找到。"
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "搜索关键词或问题"}
                    },
                    "required": ["query"],
                },
                handler=web_search_handler,
            )
        )
    if center is None:
        return tools

    for plugin_id, plugin in sorted(center.plugins.plugins.items()):
        if not plugin.enabled or plugin.context is None:
            continue
        manifest_descriptions = {
            str(t.get("name")): str(t.get("description") or "")
            for t in (plugin.manifest.tools or [])
            if isinstance(t, dict)
        }
        for tool_name, (schema, _handler) in sorted(plugin.context.registered_tools.items()):
            full_name = f"plugin__{plugin_id}__{tool_name}"
            tools.append(
                AgentTool(
                    name=full_name,
                    description=manifest_descriptions.get(tool_name) or f"插件 {plugin_id} 的工具 {tool_name}",
                    parameters=schema if isinstance(schema, dict) else {"type": "object", "properties": {}},
                    handler=lambda args, p=plugin_id, n=tool_name: center.plugins.call_plugin_tool(n, args),
                )
            )

    for server_id, client in sorted(center.mcp.clients.items()):
        for tool_name, spec in sorted(client.tools.items()):
            # 智能体只自动调用只读工具；写入/执行类必须由用户在 MCP 页面明确确认
            if spec.risk_level != ToolRiskLevel.READ_ONLY:
                continue
            tools.append(
                AgentTool(
                    name=f"mcp__{server_id}__{tool_name}",
                    description=spec.description or f"MCP {server_id} 的只读工具 {tool_name}",
                    parameters=spec.input_schema if isinstance(spec.input_schema, dict) else {"type": "object", "properties": {}},
                    handler=lambda args, c=client, n=tool_name: c.call_tool(n, args),
                )
            )
    return tools


def execute_agent_tool(tools: List[AgentTool], name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
    by_name = {tool.name: tool for tool in tools}
    tool = by_name.get(name)
    if tool is None:
        # 模型偶尔会省略命名空间；仅在后缀唯一匹配时兼容，避免误调用错误工具
        suffixes = [t for t in tools if t.name.endswith("__" + name)]
        if len(suffixes) == 1:
            tool = suffixes[0]
    if tool is None:
        return {"ok": False, "error": f"未知工具：{name}"}
    try:
        result = tool.handler(arguments if isinstance(arguments, dict) else {})
        return result if isinstance(result, dict) else {"ok": True, "result": result}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


def extract_json_object(text: str) -> Optional[Dict[str, Any]]:
    raw = (text or "").strip()
    if not raw:
        return None
    candidates = [raw]
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", raw, re.S | re.I)
    if fence:
        candidates.insert(0, fence.group(1))
    start = raw.find("{")
    end = raw.rfind("}")
    if start >= 0 and end > start:
        candidates.append(raw[start : end + 1])
    for candidate in candidates:
        try:
            obj = json.loads(candidate)
        except Exception:
            continue
        if isinstance(obj, dict):
            return obj
    return None


class LocalAgentModel:
    """让本地 llama-server 用文本 JSON 协议做多步工具规划。"""

    def __init__(
        self,
        endpoint_url: str,
        api_key: str,
        tools: List[AgentTool],
        *,
        timeout: float = 120.0,
        model: str = "",
        system_prompt: str = "",
        strict_json: bool = False,
        deadline: Optional[float] = None,
        cancel_event: Optional[threading.Event] = None,
        max_prompt_chars: int = 5200,
        max_output_tokens: int = 768,
        use_response_format: bool = True,
    ) -> None:
        base = (endpoint_url or "").strip().rstrip("/")
        if base and not base.endswith("/chat/completions"):
            base = base + "/chat/completions"
        self.endpoint_url = base
        self.api_key = api_key
        self.tools = tools
        self.timeout = timeout
        self.model = model.strip()
        self.system_prompt = system_prompt.strip()
        self.strict_json = strict_json
        self.deadline = deadline
        self.cancel_event = cancel_event
        self.max_prompt_chars = max(1200, int(max_prompt_chars))
        self.max_output_tokens = max(128, int(max_output_tokens or 768))
        self.use_response_format = bool(use_response_format)
        # None=还没试过；False=服务端不支持 response_format/json_schema，后续自动跳过
        self.response_format_supported: Optional[bool] = None

    def _tool_prompt(self) -> str:
        if not self.tools:
            if self.strict_json:
                return "当前没有可用工具。请直接输出 JSON：{\"thought\":\"简短思考\",\"content\":\"最终回答\"}。"
            return "当前没有可用工具。请直接用自然语言回答，不要输出 JSON 或思考过程。"
        lines = ["可用工具（只能使用以下名称，不得编造）："]
        for tool in self.tools:
            lines.append(
                f"- {tool.name}: {tool.description}\n  parameters: {json.dumps(tool.parameters, ensure_ascii=False)}"
            )
        return "\n".join(lines)

    @staticmethod
    def _transcript(messages: List[Dict[str, Any]]) -> str:
        lines: List[str] = []
        for message in messages:
            role = str(message.get("role") or "user")
            if role == "system":
                continue
            name = str(message.get("name") or "")
            prefix = role + (f"[{name}]" if name else "")
            lines.append(f"{prefix}: {str(message.get('content') or '')}")
        return "\n\n".join(lines)

    def _trim_transcript(self, messages: List[Dict[str, Any]], budget: int) -> str:
        """只保留首条用户请求和最近若干消息，把工具循环限制在 4096 token 内。"""
        if budget <= 0:
            return ""
        parts: List[str] = []
        used = 0
        if messages:
            first_txt = self._transcript([messages[0]])
            cap = min(len(first_txt), max(300, budget // 2))
            first_txt = first_txt[:cap] + ("…" if len(first_txt) > cap else "")
            parts.append(first_txt)
            used += len(first_txt) + 2
        tail: List[str] = []
        for message in reversed(messages[1:] if len(messages) > 1 else []):
            remaining = budget - used - 2
            if remaining <= 60:
                break
            txt = self._transcript([message])
            cap = min(len(txt), min(1100, remaining))
            txt = txt[:cap] + ("…" if len(txt) > cap else "")
            tail.append(txt)
            used += len(txt) + 2
        tail.reverse()
        return "\n\n".join(parts + tail)

    def _build_model_messages(
        self,
        messages: List[Dict[str, Any]],
        *,
        max_prompt_chars: Optional[int] = None,
    ) -> List[Dict[str, str]]:
        custom_prompt = self.system_prompt + "\n\n" if self.system_prompt else ""
        delegate_note = ""
        if any(tool.name == "delegate_task" for tool in self.tools):
            delegate_note = (
                "当前有子模型/子智能体可用。用户的目标如果提到子模型、子智能体、delegate_task，"
                "或要求双模型协作，必须先调用 delegate_task 把具体任务交给对应 agent_id，"
                "等真实结果返回后再汇总，不能跳过子模型自己直接回答。\n"
            )

        def compose(transcript: str) -> str:
            if self.strict_json:
                head = (
                    "你是 PerchLM 本地工具智能体。请只输出一个合法 JSON 对象，不要 Markdown 代码块或额外文字。\n"
                    "需要调用工具时输出：{\"thought\":\"简短思考\",\"tool_call\":{\"name\":\"<工具名>\",\"arguments\":{...}}}\n"
                    "信息足够或无法继续时输出：{\"thought\":\"简短思考\",\"content\":\"<根据真实结果写出的最终回答>\"}\n"
                    "注意：尖括号只是格式占位符，必须替换成真实工具名或真实回答；禁止照抄“最终回答”之类的占位文字。\n"
                )
                tail = "请基于以上内容，现在只输出一个 JSON 对象。"
                content_note = "content 必须直接回应用户问题，并引用工具结果中的关键数字或文字；不能只写一句“最终回答”。"
                next_note = "如果对话记录最后一条是成功的工具返回，且结果已经能回答用户问题，下一步必须输出 content，不得再次调用相同工具或相同参数。"
            else:
                # 子智能体（strict_json=False）优先说人话：1.5B 经常把 JSON 协议
                # 原文（甚至截断）当回答交回，污染主模型。只有真的调用工具才用 JSON。
                head = (
                    "你是 PerchLM 子智能体。信息足够或没有工具可用时，请直接用自然语言回答，"
                    "不要输出 JSON、不要输出 thought/content 外壳或其他思考过程。\n"
                    "只有确实需要调用工具时，才输出一个 JSON 对象（不要 Markdown 代码块或额外文字）："
                    "{\"thought\":\"简短思考\",\"tool_call\":{\"name\":\"<工具名>\",\"arguments\":{...}}}\n"
                    "工具结果返回后，如果信息已足够，请直接用自然语言给出最终回答。\n"
                )
                tail = "请基于以上内容作答：需要调用工具时才输出 JSON；否则直接输出自然语言回答。"
                content_note = "回答必须直接回应用户问题，并引用工具结果中的关键数字或文字；不能只写一句“最终回答”。"
                next_note = "如果对话记录最后一条是成功的工具返回，且结果已经能回答用户问题，下一步必须直接给出最终回答，不得再次调用相同工具或相同参数。"
            return "".join([
                head,
                f"{delegate_note}",
                "调用工具时必须逐字保留用户原始问题中的括号、数字、单位和专有名词，不能擅自改变运算顺序。\n",
                f"{content_note}\n",
                f"{next_note}\n",
                "同一个工具通常只需要调用一次；只有缺少新的必要信息时才再次调用。\n",
                "你只能依据真实工具返回结果推理，不能编造工具结果。\n\n",
                f"{self._tool_prompt()}\n\n",
                f"{custom_prompt}",
                f"{AGENT_SYSTEM_PROMPT}\n\n",
                "对话记录（包含之前的工具调用与观察结果）：\n",
                f"{transcript}\n\n",
                f"{tail}",
            ])

        transcript = self._transcript(messages)
        system = compose(transcript)
        limit = max_prompt_chars if max_prompt_chars is not None else self.max_prompt_chars
        if len(system) > limit:
            # 先按总字符预算裁历史，再在本地模型返回 HTTP 400 时进一步缩短。
            base_len = len(compose(""))
            budget = max(450, limit - base_len - 80)
            transcript = self._trim_transcript(messages, budget)
            system = compose(transcript)
        return [{"role": "system", "content": system}]

    @staticmethod
    def _last_tool_observation(messages: List[Dict[str, Any]]) -> str:
        for message in reversed(messages):
            if str(message.get("role") or "") == "tool":
                return str(message.get("content") or "")
        return ""

    def __call__(self, messages: List[Dict[str, Any]]) -> Dict[str, Any]:
        if not self.endpoint_url:
            raise RuntimeError("未找到本地模型接口，请先在对话页启动本地模型")
        if self.cancel_event is not None and self.cancel_event.is_set():
            raise RuntimeError("主智能体已停止，取消子智能体模型调用")
        request_timeout = self.timeout
        if self.deadline is not None:
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("子智能体已超过总运行时限")
            request_timeout = max(0.1, min(self.timeout, remaining))
        payload = {
            "model": self.model or "local",
            "stream": False,
            "temperature": 0.2,
            "top_p": 0.9,
            "max_tokens": min(1024, self.max_output_tokens),
            "messages": self._build_model_messages(messages),
        }
        if self.strict_json and self.use_response_format and self.response_format_supported is not False:
            payload["response_format"] = AGENT_STEP_RESPONSE_FORMAT
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        def _post(body: Dict[str, Any]) -> Dict[str, Any]:
            req = Request(
                self.endpoint_url,
                data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                headers=headers,
                method="POST",
            )
            with urlopen(req, timeout=request_timeout) as resp:
                return json.loads(resp.read().decode("utf-8", errors="ignore"))

        def _post_compatible(body: Dict[str, Any]) -> Dict[str, Any]:
            """先按 JSON schema 受限解码请求；老服务端不认 response_format 时去掉再试。"""
            try:
                return _post(body)
            except HTTPError as exc:
                if exc.code != 400 or "response_format" not in body:
                    raise
                detail = ""
                try:
                    detail = str(exc.read().decode("utf-8", errors="ignore"))[:800]
                except Exception:
                    detail = ""
                low = detail.lower()
                schema_markers = ("response_format", "json_schema", "json schema", "grammar", "structured")
                if not any(marker in low for marker in schema_markers):
                    raise
                # 服务端不支持 response_format：记住，下次直接不带，退回“提示词协议 + 修复重问”。
                body.pop("response_format", None)
                self.response_format_supported = False
                return _post(body)

        try:
            data = _post_compatible(payload)
        except HTTPError as exc:
            if exc.code != 400:
                raise
            # 本地 llama-server 在超过 n_ctx 时返回 400。自动再压一次上下文；
            # 主要是防 4096 上下文被预搜索 + 工具观察挤爆。
            payload["messages"] = self._build_model_messages(
                messages,
                # 原来是 max(3200, 预算-1500)：低上下文（预算 2304）时反而会放大到 3200，
                # 这里改成跟着当前预算缩，最低 1200。
                max_prompt_chars=max(1200, self.max_prompt_chars - 1500),
            )
            try:
                data = _post_compatible(payload)
            except HTTPError as exc2:
                raise RuntimeError(
                    f"模型接口返回 HTTP {exc2.code}（缩短上下文后仍失败）：{exc2.reason}"
                ) from exc2
        if self.cancel_event is not None and self.cancel_event.is_set():
            raise RuntimeError("主智能体已停止，取消子智能体模型结果")
        if self.deadline is not None and time.monotonic() >= self.deadline:
            raise TimeoutError("子智能体已超过总运行时限")
        content = str(data["choices"][0]["message"].get("content") or "")
        parsed = extract_json_object(content)
        if parsed is None:
            # 协议修复：最多重问 1 次，明确要求只输出 JSON；仍失败则按明确失败处理（strict）。
            repaired_payload = dict(payload)
            repaired_payload["messages"] = self._build_model_messages(
                list(messages)
                + [
                    {"role": "assistant", "content": content[:1200]},
                    {
                        "role": "user",
                        "content": (
                            "上次输出不是合法 JSON 对象。请只输出一个合法 JSON 对象，不要代码块或解释："
                            "需要调用工具时用 {\"thought\":\"简短思考\",\"tool_call\":{\"name\":\"工具名\",\"arguments\":{}}}；"
                            "否则用 {\"thought\":\"简短思考\",\"content\":\"最终正文\"}。"
                        ),
                    },
                ]
            )
            try:
                data = _post_compatible(repaired_payload)
                content = str(data["choices"][0]["message"].get("content") or "")
                parsed = extract_json_object(content)
            except Exception:
                parsed = None
        if parsed is None:
            if self.strict_json:
                raise ValueError("模型未按智能体 JSON 协议输出（已自动修复重试 1 次仍失败）")
            return {
                "thought": "模型未按智能体 JSON 协议输出",
                "content": content.strip() or "模型没有返回内容。",
            }
        if parsed.get("tool_call"):
            return {"thought": str(parsed.get("thought") or ""), "tool_call": parsed["tool_call"]}
        if self.strict_json and "content" not in parsed:
            raise ValueError("模型 JSON 缺少 content 或 tool_call 字段")
        if "content" in parsed:
            answer = str(parsed.get("content") or "").strip()
            placeholders = {"最终正文", "最终回答", "最终答案", "真实回答", "根据真实结果写出的最终回答", "<根据真实结果写出的最终回答>"}
            if answer in placeholders or (answer.startswith("<") and answer.endswith(">")):
                observation = self._last_tool_observation(messages)
                if observation:
                    # 小模型会照抄提示词占位符；用真实工具结果兜底，避免“最终回答”这种空话
                    answer = "工具返回结果：" + observation[:1200]
            return {"thought": str(parsed.get("thought") or ""), "content": answer}
        # 只有 thought 字段：当作最终说明，避免空轮次
        return {
            "thought": str(parsed.get("thought") or ""),
            "content": content.strip() or "模型没有返回最终回答。",
        }


def build_agent_loop(
    center: Optional[ExtensionCenter],
    endpoint_url: str,
    api_key: str,
    *,
    max_steps: int = 6,
    subagent_config_path: Optional[Path] = None,
    subagent_event_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
    subagent_agents: Optional[List[Any]] = None,
    web_search_handler: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None,
    extra_tools: Optional[List[AgentTool]] = None,
    max_observation_chars: int = 2000,
    prompt_char_budget: int = 0,
    max_output_tokens: int = 0,
) -> tuple[AgentLoop, List[AgentTool]]:
    tools = build_agent_tools(center, web_search_handler=web_search_handler)
    if extra_tools:
        tools.extend(extra_tools)
    subagents = SubagentManager(
        center,
        endpoint_url,
        api_key,
        tools,
        config_path=subagent_config_path,
        on_event=subagent_event_callback,
        agents=subagent_agents,
        safe_tool_names={tool.name for tool in tools},
    )
    if subagents.has_enabled_agents:
        tools.append(subagents.build_delegate_tool())
    # 主智能体必须按 JSON 协议输出；非协议文本不得被当作 completed 最终回答（strict=True）。
    model_kwargs: Dict[str, Any] = {}
    if int(prompt_char_budget or 0) > 0:
        model_kwargs["max_prompt_chars"] = int(prompt_char_budget)
    if int(max_output_tokens or 0) > 0:
        model_kwargs["max_output_tokens"] = int(max_output_tokens)
    model = LocalAgentModel(endpoint_url, api_key, tools, strict_json=True, **model_kwargs)
    loop = AgentLoop(
        model,
        lambda name, args: execute_agent_tool(tools, name, args),
        max_steps=max_steps,
        max_observation_chars=max_observation_chars,
        # 委派失败由 SubagentManager 约束；跑脚本失败不能自动重跑（可能有副作用），
        # 应由主模型先 write_file 修脚本再显式调用。
        no_retry_tools={"delegate_task", "run_python_file"},
        on_abort=subagents.abort,
    )
    # 保留管理器引用，便于调用方检查委派次数及后续扩展运行详情。
    loop.subagent_manager = subagents
    return loop, tools
