"""主智能体 + 子智能体：本地配置、串行委派与生命周期管理。"""

from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from extensions.agent.loop import AgentLoop
from perchlm.core.config import DEFAULT_APP_HOME


MAX_DELEGATIONS_PER_RUN = 3
MAX_SUBAGENT_RESULT_CHARS = 1600
MAX_SUBAGENT_TASK_CHARS = 4000
DEFAULT_SUBAGENT_PROMPT = (
    "你是 PerchLM 的子智能体。独立完成主智能体委派的具体任务，"
    "只能依据真实工具结果作答；无法完成时明确说明原因。"
)

_AGENT_ID_RE = re.compile(r"[a-z][a-z0-9_-]{0,31}")


def subagent_deliverable_text(text: str) -> str:
    """清洗子模型（strict_json=False）交回的最终文本。

    1.5B 子模型有时把 {"thought":"...","content":"..."} 协议 JSON 原文当回答，
    甚至输出到一半被截断。这类文本不能当成成功结果交给主模型：
    - 正常自然语言：原样返回；
    - 完整 JSON 且带 content：只取 content 正文；
    - 截断 / 只有 thought / 只有 tool_call 的 JSON：返回空串，由调用方标为失败。
    """
    raw = str(text or "").strip()
    if not raw:
        return ""
    if raw in {"最终正文", "最终回答", "最终答案", "简短思考", "一致", "复核一致"}:
        return ""
    head = raw.lstrip()
    if not head.startswith(("{", "```")):
        return raw
    try:
        from perchlm.core.response_contract import extract_deliverable_text

        extracted = extract_deliverable_text(raw).strip()
    except Exception:
        return ""
    if not extracted or extracted.lstrip().startswith(("{", "[")):
        return ""
    return extracted


def _as_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        text = value.strip().lower()
        if text in {"1", "true", "yes", "on"}:
            return True
        if text in {"0", "false", "no", "off", ""}:
            return False
    return default


def _bounded_int(value: Any, default: int, minimum: int, maximum: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = default
    return max(minimum, min(maximum, number))


@dataclass
class SubagentConfig:
    id: str
    name: str
    enabled: bool = False
    system_prompt: str = DEFAULT_SUBAGENT_PROMPT
    max_steps: int = 3
    timeout_seconds: int = 90
    endpoint_url: str = ""
    api_key: str = ""
    model: str = ""
    tools: List[str] = field(default_factory=list)
    max_prompt_chars: int = 3200
    max_output_tokens: int = 512

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> "SubagentConfig":
        if not isinstance(raw, dict):
            raise ValueError("子智能体配置必须是 JSON 对象")
        agent_id = str(raw.get("id") or "").strip()
        if not _AGENT_ID_RE.fullmatch(agent_id):
            raise ValueError("ID 需为 1–32 位小写字母/数字/下划线/短横线，并以字母开头")
        name = str(raw.get("name") or agent_id).strip()
        if not name or len(name) > 80:
            raise ValueError("名称不能为空且不能超过 80 个字符")
        endpoint_url = str(raw.get("endpoint_url") or "").strip().rstrip("/")
        if endpoint_url and not endpoint_url.lower().startswith(("http://", "https://")):
            raise ValueError("独立接口地址必须以 http:// 或 https:// 开头")
        raw_tools = raw.get("tools", [])
        if not isinstance(raw_tools, list):
            raw_tools = []
        tools: List[str] = []
        for item in raw_tools:
            tool_name = str(item or "").strip()
            if tool_name and tool_name != "delegate_task" and tool_name not in tools:
                tools.append(tool_name)
        prompt = str(raw.get("system_prompt") or DEFAULT_SUBAGENT_PROMPT).strip()
        return cls(
            id=agent_id,
            name=name,
            enabled=_as_bool(raw.get("enabled"), False),
            system_prompt=prompt or DEFAULT_SUBAGENT_PROMPT,
            max_steps=_bounded_int(raw.get("max_steps"), 3, 1, 12),
            timeout_seconds=_bounded_int(raw.get("timeout_seconds"), 90, 5, 600),
            endpoint_url=endpoint_url,
            api_key=str(raw.get("api_key") or ""),
            model=str(raw.get("model") or "").strip(),
            tools=tools,
            max_prompt_chars=_bounded_int(raw.get("max_prompt_chars"), 3200, 1200, 20000),
            max_output_tokens=_bounded_int(raw.get("max_output_tokens"), 512, 128, 8192),
        )

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def default_subagents() -> List[SubagentConfig]:
    """示例默认禁用；只有用户明确启用后才会进入主智能体工具清单。"""
    return [
        SubagentConfig(
            id="researcher",
            name="资料检索员（示例）",
            enabled=False,
            system_prompt="你是资料检索员，只依据检索结果回答，并保留文件和页码等出处。",
            max_steps=3,
            tools=["kb_search"],
        ),
        SubagentConfig(
            id="reviewer",
            name="复核员（示例）",
            enabled=False,
            system_prompt="你是复核员。检查任务中的结论是否被已有材料支持，指出遗漏和不确定性。",
            max_steps=2,
            tools=[],
        ),
    ]


class SubagentStore:
    """容错读写 agents.json；损坏文件只报告错误，不阻断主智能体。"""

    def __init__(self, config_path: Optional[Path] = None) -> None:
        self.config_path = Path(config_path) if config_path else DEFAULT_APP_HOME / "agents.json"
        self.last_errors: List[str] = []

    def load(self) -> List[SubagentConfig]:
        self.last_errors = []
        if not self.config_path.exists():
            return default_subagents()
        try:
            raw = json.loads(self.config_path.read_text(encoding="utf-8-sig"))
            if not isinstance(raw, dict) or not isinstance(raw.get("agents", []), list):
                raise ValueError("根节点或 agents 字段格式不正确")
        except Exception as exc:  # noqa: BLE001
            self.last_errors.append(f"子智能体配置读取失败：{exc}")
            return []

        agents: List[SubagentConfig] = []
        seen: set[str] = set()
        for index, item in enumerate(raw.get("agents", []), 1):
            try:
                agent = SubagentConfig.from_dict(item)
                if agent.id in seen:
                    raise ValueError(f"ID {agent.id} 重复")
                agents.append(agent)
                seen.add(agent.id)
            except Exception as exc:  # noqa: BLE001
                self.last_errors.append(f"第 {index} 个子智能体配置已跳过：{exc}")
        return agents

    def save(self, agents: List[SubagentConfig]) -> None:
        normalized = [agent if isinstance(agent, SubagentConfig) else SubagentConfig.from_dict(agent) for agent in agents]
        ids = [agent.id for agent in normalized]
        if len(ids) != len(set(ids)):
            raise ValueError("子智能体 ID 不能重复")
        payload = {"agents": [agent.to_dict() for agent in normalized]}
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = self.config_path.with_name(self.config_path.name + ".tmp")
        try:
            temp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            temp_path.replace(self.config_path)
        finally:
            if temp_path.exists():
                try:
                    temp_path.unlink()
                except OSError:
                    pass


class SubagentManager:
    """一次主智能体运行对应一个管理器；所有委派均在当前工作线程串行执行。"""

    def __init__(
        self,
        center: Any,
        endpoint_url: str,
        api_key: str,
        parent_tools: List[Any],
        *,
        config_path: Optional[Path] = None,
        on_event: Optional[Callable[[Dict[str, Any]], None]] = None,
        max_result_chars: int = MAX_SUBAGENT_RESULT_CHARS,
        agents: Optional[List[SubagentConfig]] = None,
        safe_tool_names: Optional[set[str]] = None,
    ) -> None:
        self.center = center
        self.endpoint_url = endpoint_url
        self.api_key = api_key
        # 与宿主当前安全工具清单取交集：即使调用方误传高权限工具，子智能体也无法获得。
        if safe_tool_names is not None:
            safe_names: set[str] = set(safe_tool_names)
        elif center is not None:
            from perchlm.core.tool_agent import build_agent_tools

            safe_names = {tool.name for tool in build_agent_tools(center)}
        else:
            safe_names = set()
        self.parent_tools = [
            tool
            for tool in parent_tools
            if tool.name != "delegate_task" and tool.name in safe_names
        ]
        self.store = SubagentStore(config_path)
        # 简单协作模式可以传入临时子智能体配置，不落盘、覆盖 agents.json。
        self.agents = list(agents) if agents is not None else self.store.load()
        self.on_event = on_event
        self.max_result_chars = max(200, max_result_chars)
        self._delegation_count = 0
        self._abort_event = threading.Event()
        self._active_loop: Optional[AgentLoop] = None
        self._active_lock = threading.Lock()

    @property
    def has_enabled_agents(self) -> bool:
        return any(agent.enabled for agent in self.agents)

    @property
    def delegation_count(self) -> int:
        return self._delegation_count

    def build_delegate_tool(self) -> Any:
        from perchlm.core.tool_agent import AgentTool

        enabled = [agent for agent in self.agents if agent.enabled]
        agent_lines = "；".join(f"{agent.id}={agent.name}" for agent in enabled)
        return AgentTool(
            name="delegate_task",
            description=(
                "把一个独立子任务委派给已启用的子智能体，并等待其真实结果。"
                f"可用子智能体：{agent_lines}。每轮最多 {MAX_DELEGATIONS_PER_RUN} 次，串行执行。"
                "子智能体结果仍需由你审查，不能视为已核实事实。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "agent_id": {"type": "string", "description": "已启用子智能体的 ID"},
                    "task": {"type": "string", "description": "边界清楚、可独立完成的任务"},
                },
                "required": ["agent_id", "task"],
            },
            handler=self.delegate,
        )

    @staticmethod
    def _failure(agent_id: str, error: str) -> Dict[str, Any]:
        return {"ok": False, "result": "", "error": error, "agent_id": agent_id}

    def _truncate_result(self, text: str) -> str:
        if len(text) <= self.max_result_chars:
            return text
        return text[: self.max_result_chars] + "\n...[子智能体结果过长，已截断]..."

    def _emit(self, event: Dict[str, Any]) -> None:
        if self.on_event is not None:
            try:
                self.on_event(event)
            except Exception:
                # 日志/界面回调失败不能中断已经开始的委派。
                pass

    def abort(self) -> None:
        self._abort_event.set()
        with self._active_lock:
            active = self._active_loop
        if active is not None:
            active.abort()

    def delegate(self, arguments: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(arguments, dict):
            return self._failure("", "delegate_task 参数必须是 JSON 对象")
        agent_id = str(arguments.get("agent_id") or "").strip()
        task = str(arguments.get("task") or "").strip()
        if not agent_id or not task:
            return self._failure(agent_id, "agent_id 和 task 均不能为空")
        if len(task) > MAX_SUBAGENT_TASK_CHARS:
            return self._failure(agent_id, f"委派任务不能超过 {MAX_SUBAGENT_TASK_CHARS} 字符")
        agent = next((item for item in self.agents if item.id == agent_id), None)
        if agent is None:
            return self._failure(agent_id, f"未配置子智能体：{agent_id}")
        if not agent.enabled:
            return self._failure(agent_id, f"子智能体 {agent_id} 未启用")
        if self._delegation_count >= MAX_DELEGATIONS_PER_RUN:
            return self._failure(agent_id, f"本轮主智能体最多委派 {MAX_DELEGATIONS_PER_RUN} 次")
        if self._abort_event.is_set():
            return self._failure(agent_id, "主智能体已停止，取消委派")

        self._delegation_count += 1
        started = time.monotonic()
        self._emit({
            "type": "started",
            "agent_id": agent.id,
            "agent_name": agent.name,
            "task": task,
        })
        try:
            # tool_names 是程序内部引导式复核的窄工具选项；普通模型委派不传时保持原行为。
            tool_names = arguments.get("tool_names")
            if tool_names is not None and not isinstance(tool_names, list):
                return self._failure(agent.id, "tool_names 必须是工具名数组")
            result = self._run_subagent(agent, task, tool_names=tool_names)
        except Exception as exc:  # noqa: BLE001
            result = self._failure(agent.id, f"子智能体运行异常：{exc}")
        duration_ms = round((time.monotonic() - started) * 1000.0, 2)
        self._emit({
            "type": "finished",
            "agent_id": agent.id,
            "agent_name": agent.name,
            "task": task,
            "ok": bool(result.get("ok")),
            "result": str(result.get("result") or ""),
            "error": str(result.get("error") or ""),
            "duration_ms": duration_ms,
        })
        return result

    def delegate_plain_review(
        self,
        agent_id: str,
        task: str,
        *,
        max_tokens: int = 384,
    ) -> Dict[str, Any]:
        """引导式复核专用：直接普通对话调用子模型，不注入工具/JSON 协议提示。

        1.5B 在 AgentLoop 的工具说明和 JSON 示例下容易只回“最终正文”或截断 JSON；
        这里保留委派计数与事件，但请求只是 system + user 的普通 chat completion。
        """
        agent_id = str(agent_id or "").strip()
        task = str(task or "").strip()
        if not agent_id or not task:
            return self._failure(agent_id, "复核子模型和任务均不能为空")
        agent = next((item for item in self.agents if item.id == agent_id), None)
        if agent is None:
            return self._failure(agent_id, f"未配置子智能体：{agent_id}")
        if not agent.enabled:
            return self._failure(agent_id, f"子智能体 {agent_id} 未启用")
        if self._delegation_count >= MAX_DELEGATIONS_PER_RUN:
            return self._failure(agent.id, f"本轮主智能体最多委派 {MAX_DELEGATIONS_PER_RUN} 次")
        if self._abort_event.is_set():
            return self._failure(agent.id, "主智能体已停止，取消委派")
        self._delegation_count += 1
        started = time.monotonic()
        self._emit({"type": "started", "agent_id": agent.id, "agent_name": agent.name, "task": task})
        try:
            from urllib.request import Request, urlopen

            endpoint = (agent.endpoint_url or self.endpoint_url).strip().rstrip("/")
            if not endpoint.endswith("/chat/completions"):
                endpoint += "/chat/completions"
            payload = {
                "model": agent.model or "local",
                "stream": False,
                "temperature": 0.2,
                "max_tokens": max(128, min(1024, int(max_tokens))),
                "messages": [
                    {
                        "role": "system",
                        "content": (
                            "你是复核子模型。只根据用户提供的资料直接回答具体结论和依据；"
                            "不要 JSON、工具协议、思考过程，不要只回“最终正文/最终回答/一致”等占位词。"
                        ),
                    },
                    {"role": "user", "content": task},
                ],
            }
            headers = {"Content-Type": "application/json"}
            key = agent.api_key or self.api_key
            if key:
                headers["Authorization"] = f"Bearer {key}"
            request = Request(
                endpoint,
                data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                headers=headers,
                method="POST",
            )
            with urlopen(request, timeout=float(agent.timeout_seconds)) as response:
                data = json.loads(response.read().decode("utf-8", errors="ignore"))
            raw = str(data["choices"][0]["message"].get("content") or "").strip()
            answer = subagent_deliverable_text(raw)
            if answer and answer not in {"最终正文", "最终回答", "最终答案", "一致", "复核一致"}:
                result = {"ok": True, "result": self._truncate_result(answer), "error": "", "agent_id": agent.id}
            else:
                result = self._failure(agent.id, "子模型只返回占位词或无效协议文本，没有实际复核内容")
        except Exception as exc:  # noqa: BLE001
            result = self._failure(agent.id, f"子模型普通复核调用失败：{exc}")
        duration_ms = round((time.monotonic() - started) * 1000.0, 2)
        self._emit({
            "type": "finished",
            "agent_id": agent.id,
            "agent_name": agent.name,
            "task": task,
            "ok": bool(result.get("ok")),
            "result": str(result.get("result") or ""),
            "error": str(result.get("error") or ""),
            "duration_ms": duration_ms,
        })
        return result

    def _run_subagent(
        self,
        agent: SubagentConfig,
        task: str,
        *,
        tool_names: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        # 延迟导入避免 tool_agent 注入 delegate_task 时形成模块循环。
        from perchlm.core.tool_agent import LocalAgentModel, execute_agent_tool

        available = {tool.name: tool for tool in self.parent_tools if tool.name != "delegate_task"}
        if tool_names is not None:
            requested = [str(name) for name in tool_names]
            missing = [name for name in requested if name not in available]
            if missing:
                return self._failure(agent.id, "复核限定工具当前不可用：" + "、".join(missing))
            tools = [available[name] for name in requested]
        elif agent.tools:
            missing = [name for name in agent.tools if name not in available]
            if missing:
                return self._failure(agent.id, "配置的工具当前不可用：" + "、".join(missing))
            tools = [available[name] for name in agent.tools]
        else:
            tools = list(available.values())

        endpoint = agent.endpoint_url or self.endpoint_url
        api_key = agent.api_key or self.api_key
        deadline = time.monotonic() + agent.timeout_seconds
        model = LocalAgentModel(
            endpoint,
            api_key,
            tools,
            timeout=float(agent.timeout_seconds),
            model=agent.model,
            system_prompt=agent.system_prompt,
            # 小模型时常直接给自然语言；接受它作为子智能体回答，工具调用仍要求 JSON。
            strict_json=False,
            max_prompt_chars=int(agent.max_prompt_chars),
            max_output_tokens=int(agent.max_output_tokens),
            deadline=deadline,
            cancel_event=self._abort_event,
        )

        def _execute(name: str, args: Dict[str, Any]) -> Dict[str, Any]:
            if self._abort_event.is_set():
                return {"ok": False, "error": "主智能体已停止，子智能体工具调用被取消"}
            if time.monotonic() >= deadline:
                return {"ok": False, "error": f"子智能体超过 {agent.timeout_seconds} 秒总时限"}
            result = execute_agent_tool(tools, name, args)
            if time.monotonic() >= deadline:
                return {"ok": False, "error": f"子智能体超过 {agent.timeout_seconds} 秒总时限"}
            return result

        loop = AgentLoop(
            model,
            _execute,
            max_steps=agent.max_steps,
            max_observation_chars=1200,
            system_prompt=agent.system_prompt,
            cancel_event=self._abort_event,
        )
        with self._active_lock:
            self._active_loop = loop
        if self._abort_event.is_set():
            loop.abort()
        try:
            result = loop.run(
                task,
                on_step=lambda step: self._emit({
                    "type": "step",
                    "agent_id": agent.id,
                    "agent_name": agent.name,
                    "task": task,
                    "step": step,
                }),
            )
        finally:
            with self._active_lock:
                if self._active_loop is loop:
                    self._active_loop = None

        if self._abort_event.is_set() or result.stopped_reason == "aborted":
            return self._failure(agent.id, "子智能体已随主智能体停止")
        if time.monotonic() >= deadline:
            return self._failure(agent.id, f"子智能体超过 {agent.timeout_seconds} 秒总时限")
        if result.stopped_reason == "max_steps":
            return self._failure(agent.id, f"子智能体达到 {agent.max_steps} 步上限，未能完成")
        if result.stopped_reason != "completed":
            reason = result.final_answer.strip() or f"运行状态：{result.stopped_reason}"
            return self._failure(agent.id, reason[:400])
        # 中间某一步工具失败后模型可能已换策略并完成；以最终 completed 结果为准。
        # 失败步骤仍会出现在 step 事件里，供父智能体和界面检查。
        raw_answer = result.final_answer.strip()
        answer = subagent_deliverable_text(raw_answer)
        if not answer:
            if raw_answer:
                return self._failure(
                    agent.id,
                    "子智能体返回的是未完成/未清洗的 JSON 或工具协议文本，没有可用的正式回答"
                    "（常见于小模型输出被截断）。请换一种更具体的委派任务，或由主模型直接完成；"
                    "不要原样重复同一个委派。",
                )
            return self._failure(agent.id, "子智能体返回了空结果")
        return {
            "ok": True,
            "result": self._truncate_result(answer),
            "error": "",
            "agent_id": agent.id,
        }
