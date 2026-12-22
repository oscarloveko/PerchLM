"""模块 2.2：多步智能体（Agent）执行循环。

特性：
- 规划 -> 调用工具（知识库/MCP/插件）-> 观察 -> 再规划，默认步数上限 8
- 可随时中止（abort）、每步状态可观测（AgentStepTrace）
- 工具结果过长截断保护，防止上下文爆炸
- 单步工具报错自动重试 1 次，仍失败则将错误反馈给模型由其换策略或向用户说明，不崩溃
- 内置防编造工具结果的系统提示词模板
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from extensions.common import CapabilityState, ErrorCode


AGENT_SYSTEM_PROMPT = (
    "你是 PerchLM 本地智能体。你只能依据真实工具返回结果进行推理与总结。\n"
    "1. 当需要查询本地知识库或外部状态时，必须发起工具调用，严禁编造工具结果。\n"
    "2. 若工具报错或返回空结果，请尝试替代策略或如实向用户说明无法继续。\n"
    "3. 信息充分时立即输出最终回答并停止循环。"
)


@dataclass
class AgentStepTrace:
    step_index: int
    thought: str
    tool_name: Optional[str] = None
    tool_args: Optional[Dict[str, Any]] = None
    observation: str = ""
    ok: bool = True
    duration_ms: float = 0.0


@dataclass
class AgentRunResult:
    final_answer: str
    steps: List[AgentStepTrace] = field(default_factory=list)
    stopped_reason: str = "completed"  # completed | fallback | incomplete | error | max_steps | aborted
    execution_strategy: str = ""
    route_reason: str = ""
    deliverable_detail: str = ""


class AgentLoop:
    """支持工具调用、重试与截断保护的多步智能体循环。"""

    def __init__(
        self,
        model_step_fn: Callable[[List[Dict[str, Any]]], Dict[str, Any]],
        tool_executor: Callable[[str, Dict[str, Any]], Dict[str, Any]],
        *,
        max_steps: int = 8,
        max_observation_chars: int = 2000,
        system_prompt: str = AGENT_SYSTEM_PROMPT,
        cancel_event: Optional[threading.Event] = None,
        no_retry_tools: Optional[set[str]] = None,
        on_abort: Optional[Callable[[], None]] = None,
    ) -> None:
        self.model_step_fn = model_step_fn
        self.tool_executor = tool_executor
        self.max_steps = max(1, max_steps)
        self.max_observation_chars = max(200, max_observation_chars)
        self.system_prompt = system_prompt.strip() or AGENT_SYSTEM_PROMPT
        self.state = CapabilityState(name="agent_loop")
        self._abort_event = threading.Event()
        self._cancel_event = cancel_event
        self._no_retry_tools = no_retry_tools or set()
        self._on_abort = on_abort

    def abort(self) -> None:
        self._abort_event.set()
        if self._on_abort is not None:
            self._on_abort()

    def _is_aborted(self) -> bool:
        return self._abort_event.is_set() or (
            self._cancel_event is not None and self._cancel_event.is_set()
        )

    def _aborted_result(self, traces: List[AgentStepTrace]) -> AgentRunResult:
        self.state.record("WARN", ErrorCode.AGENT_ABORTED, "用户主动中止智能体循环")
        return AgentRunResult(
            final_answer="已根据用户指令中止当前任务。",
            steps=traces,
            stopped_reason="aborted",
        )

    def _truncate(self, text: str) -> str:
        if len(text) <= self.max_observation_chars:
            return text
        return text[: self.max_observation_chars] + "\n...[工具输出过长，已自动截断保护上下文]..."

    def run(
        self,
        user_query: str,
        on_step: Optional[Callable[[AgentStepTrace], None]] = None,
    ) -> AgentRunResult:
        self._abort_event.clear()
        if not self.state.enabled:
            return AgentRunResult(final_answer="智能体模块已关闭。", stopped_reason="disabled")

        messages: List[Dict[str, Any]] = [
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": user_query},
        ]
        traces: List[AgentStepTrace] = []
        seen_calls: dict[tuple[str, str], str] = {}
        seen_failures: dict[tuple[str, str], str] = {}
        repeat_nudges = 0

        for step_idx in range(1, self.max_steps + 1):
            if self._is_aborted():
                return self._aborted_result(traces)

            t0 = time.monotonic()
            try:
                resp = self.model_step_fn(messages)
            except Exception as exc:
                self.state.record("ERROR", ErrorCode.AGENT_MODEL_ERROR, f"模型调用失败：{exc}")
                return AgentRunResult(
                    final_answer=f"模型调用失败，智能体已中止：{exc}",
                    steps=traces,
                    stopped_reason="error",
                )
            if self._is_aborted():
                return self._aborted_result(traces)
            if not isinstance(resp, dict):
                self.state.record("ERROR", ErrorCode.AGENT_MODEL_ERROR, "模型返回格式错误（不是 JSON 对象）")
                return AgentRunResult(
                    final_answer="模型返回格式错误，智能体已中止。",
                    steps=traces,
                    stopped_reason="error",
                )
            thought = str(resp.get("thought", ""))
            tool_call = resp.get("tool_call")

            # 无工具调用 -> 输出最终答案
            if not tool_call:
                ans = str(resp.get("content", "")).strip()
                trace = AgentStepTrace(
                    step_index=step_idx,
                    thought=thought or "信息充分，生成最终回答",
                    observation=ans,
                    ok=True,
                    duration_ms=round((time.monotonic() - t0) * 1000.0, 2),
                )
                traces.append(trace)
                if on_step:
                    on_step(trace)
                return AgentRunResult(final_answer=ans, steps=traces, stopped_reason="completed")

            if not isinstance(tool_call, dict) or not tool_call.get("name"):
                self.state.record("ERROR", ErrorCode.AGENT_MODEL_ERROR, "模型返回的 tool_call 缺少工具名")
                return AgentRunResult(
                    final_answer="模型返回的工具调用格式错误，智能体已中止。",
                    steps=traces,
                    stopped_reason="error",
                )
            t_name = str(tool_call["name"])
            raw_args = tool_call.get("arguments") or {}
            t_args = dict(raw_args) if isinstance(raw_args, dict) else {}

            # 小模型容易在拿到结果后反复调用同一个工具；检测完全相同的调用并停止循环，
            # 直接把已经真实得到的工具结果交给用户，避免一直耗到 max_steps。
            try:
                call_key = (t_name, json.dumps(t_args, sort_keys=True, ensure_ascii=False, default=str))
            except Exception:
                call_key = (t_name, repr(t_args))
            if call_key in seen_calls:
                observation = seen_calls[call_key]
                self.state.record("WARN", ErrorCode.AGENT_REPEATED_CALL, f"检测到重复工具调用：{t_name}")
                trace = AgentStepTrace(
                    step_index=step_idx,
                    thought=thought or "检测到重复工具调用，提醒模型继续下一步",
                    tool_name=t_name,
                    tool_args=t_args,
                    observation=observation,
                    ok=True,
                    duration_ms=round((time.monotonic() - t0) * 1000.0, 2),
                )
                traces.append(trace)
                if on_step:
                    on_step(trace)
                # 不再一发现重复就终止：小模型常卡在“再委派一次/再搜一次”，
                # 给它最多两次明确提醒，让它改用 write_file/run_python_file 或直接收尾。
                if repeat_nudges >= 2:
                    return AgentRunResult(
                        final_answer="模型重复调用同一个工具；以下是该工具已经返回的真实结果：\n" + observation,
                        steps=traces,
                        stopped_reason="repeated_tool_call",
                    )
                repeat_nudges += 1
                messages.append({"role": "assistant", "content": f"调用工具 {t_name}({t_args})"})
                messages.append({"role": "tool", "name": t_name, "content": observation})
                messages.append({
                    "role": "user",
                    "content": (
                        "系统提醒：你刚才用完全相同的参数重复调用了同一个工具，结果已经返回过，"
                        "不要再次重复调用。请立即推进任务：信息已经足够就直接给出最终回答；"
                        "若用户要求创建/更新文件或运行脚本，请现在调用 write_file / run_python_file "
                        "等工具完成（写文件和运行脚本由你直接用工具完成，不要再委派子模型）。"
                    ),
                })
                continue
            # 委派失败要交还主智能体决定是否重试；次数上限由 SubagentManager 单独约束，
            # 不能被通用“重复失败调用”保护提前截断。
            if call_key in seen_failures and t_name not in self._no_retry_tools:
                error_text = seen_failures[call_key]
                self.state.record("WARN", ErrorCode.AGENT_REPEATED_CALL, f"检测到重复失败工具调用：{t_name}")
                return AgentRunResult(
                    final_answer="模型重复调用同一个失败工具，智能体已停止：\n" + error_text,
                    steps=traces,
                    stopped_reason="repeated_tool_call",
                )

            # 执行工具（失败自动重试 1 次）
            exec_res = self._execute_with_retry(t_name, t_args)
            if exec_res.get("ok"):
                obs_text = self._truncate(str(exec_res.get("result")))
                seen_calls[call_key] = obs_text
            else:
                err_text = str(exec_res.get("error") or "未知工具错误")
                seen_failures[call_key] = err_text
                obs_text = self._truncate("工具执行失败：" + err_text)

            trace = AgentStepTrace(
                step_index=step_idx,
                thought=thought,
                tool_name=t_name,
                tool_args=t_args,
                observation=obs_text,
                ok=bool(exec_res.get("ok")),
                duration_ms=round((time.monotonic() - t0) * 1000.0, 2),
            )
            traces.append(trace)
            if on_step:
                on_step(trace)

            messages.append({"role": "assistant", "content": f"调用工具 {t_name}({t_args})"})
            messages.append({"role": "tool", "name": t_name, "content": obs_text})
            if self._is_aborted():
                return self._aborted_result(traces)

        self.state.record("WARN", ErrorCode.AGENT_MAX_STEPS, f"达到最大循环步数上限 {self.max_steps}")
        return AgentRunResult(
            final_answer=f"已达到最大推理步数上限（{self.max_steps} 步），任务自动终止，请参考以上步骤日志。",
            steps=traces,
            stopped_reason="max_steps",
        )

    def _execute_with_retry(self, tool_name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        last_err = ""
        attempts = 1 if tool_name in self._no_retry_tools else 2
        for _ in range(attempts):
            try:
                res = self.tool_executor(tool_name, args)
                if not isinstance(res, dict):
                    last_err = "工具返回格式错误（不是对象）"
                    continue
                if res.get("ok"):
                    return res
                last_err = str(res.get("error", "未知工具错误"))
            except Exception as exc:
                last_err = str(exc)
        return {"ok": False, "error": last_err}
