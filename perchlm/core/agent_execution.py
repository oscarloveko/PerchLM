"""智能体执行策略与总控。

设计边界：模型负责理解、检索、抽取和创作；程序负责路由、交付契约与硬验收。
强模型继续自由工具循环；小模型只在合适的项目任务里使用引导式策略。
"""

from __future__ import annotations

import ast
import json
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from extensions.agent.loop import AgentRunResult, AgentStepTrace
from perchlm.core.model_capabilities import ModelCapabilities
from perchlm.core.response_contract import (
    extract_deliverable_text,
    looks_like_invalid_final,
    visible_char_count,
)
from perchlm.core.workspace_acceptance import (
    build_workspace_repair_prompt,
    evaluate_workspace_deliverables,
    requested_workspace_files,
)


_GUIDED_SUFFIXES = {
    ".json", ".md", ".py", ".csv", ".txt", ".html", ".yaml", ".yml", ".xml", ".js", ".css"
}
_SIZE_RE = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*b(?=$|[-_\s])", re.IGNORECASE)


@dataclass(frozen=True)
class ModelProfile:
    """路由需要的轻量模型画像；参数量识别不出时不假装知道。"""

    model_name: str = ""
    family: str = ""
    context_length: int = 4096
    parameter_billions: float = 0.0

    @property
    def tier(self) -> str:
        if self.parameter_billions <= 0:
            return "unknown"
        return "small" if self.parameter_billions <= 8.0 else "large"

    @property
    def prefers_guided(self) -> bool:
        return self.tier == "small"

    @classmethod
    def from_capabilities(
        cls,
        caps: Optional[ModelCapabilities],
        model_path: str = "",
    ) -> "ModelProfile":
        caps = caps or ModelCapabilities()
        names = [str(caps.model_name or ""), str(model_path or "")]
        size = 0.0
        for name in names:
            match = _SIZE_RE.search(name)
            if match:
                try:
                    size = float(match.group(1))
                except (TypeError, ValueError):
                    size = 0.0
                if size > 0:
                    break
        # 文件名没有参数规模时，再读少量 GGUF 元数据；失败不影响路由。
        if size <= 0 and model_path:
            try:
                from perchlm.core.model_capabilities import read_gguf_metadata

                meta = read_gguf_metadata(model_path)
                for key in ("general.size_label", "general.parameter_count"):
                    value = meta.get(key)
                    if value is None:
                        continue
                    if isinstance(value, (int, float)) and float(value) > 1_000_000:
                        size = float(value) / 1_000_000_000
                    else:
                        match = _SIZE_RE.search(str(value))
                        if match:
                            size = float(match.group(1))
                    if size > 0:
                        break
            except Exception:
                pass
        return cls(
            model_name=str(caps.model_name or Path(model_path).name),
            family=str(caps.family or ""),
            context_length=int(caps.context_length or 4096),
            parameter_billions=float(size or 0.0),
        )


@dataclass
class TaskContext:
    goal: str
    goal_for_loop: str
    current_request: str
    workspace_dir: str = ""
    search_query: str = ""
    presearch: Dict[str, Any] = field(default_factory=dict)
    workspace_before: Dict[str, Any] = field(default_factory=dict)
    has_simple_agent: bool = False
    simple_role: str = "researcher"
    longform: bool = False
    execution_mode: str = "auto"
    model_profile: ModelProfile = field(default_factory=ModelProfile)
    max_output_tokens: int = 1024
    cancel_event: Optional[threading.Event] = None
    contract_override: Optional[Dict[str, Any]] = None
    capability_profile: Any = None
    policy_override: Optional[Dict[str, Any]] = None
    source_ids: List[str] = field(default_factory=list)

    @property
    def required_files(self) -> List[str]:
        return requested_workspace_files(self.current_request)

    @property
    def guided_supported(self) -> bool:
        files = self.required_files
        return bool(
            self.workspace_dir
            and files
            and all(Path(name).suffix.lower() in _GUIDED_SUFFIXES for name in files)
        )

    @property
    def guided_auto_eligible(self) -> bool:
        return self.guided_supported and len(self.required_files) >= 2

    @property
    def cancelled(self) -> bool:
        return bool(self.cancel_event is not None and self.cancel_event.is_set())

    @property
    def requires_subagent(self) -> bool:
        return bool(
            self.has_simple_agent
            and re.search(r"子模型|子智能体|delegate_task|双模型", self.current_request, re.IGNORECASE)
        )


@dataclass
class ExecutionCallbacks:
    """UI/worker 提供给策略的窄接口，避免核心策略依赖 Qt。"""

    run_loop: Callable[[str], Any]
    run_longform: Callable[[], Any]
    plain_answer: Callable[[str, int], str]
    execute_tool: Callable[[str, Dict[str, Any]], Dict[str, Any]]
    delegate: Callable[[str, str], Dict[str, Any]]
    delegation_count: Callable[[], int]
    emit_step: Callable[[Any], None] = lambda _step: None
    emit_notice: Callable[[str], None] = lambda _text: None
    # 引导式复核可进一步限制子模型工具，避免 2048 上下文被工具说明挤爆。
    delegate_review: Optional[Callable[[str, str], Dict[str, Any]]] = None


class ExecutionStrategy:
    name = "base"
    label = "执行策略"

    def run(self, task: TaskContext, callbacks: ExecutionCallbacks) -> AgentRunResult:
        raise NotImplementedError


class FreeAgentStrategy(ExecutionStrategy):
    """原有自由工具循环 + 双模型未委派时的自动补位。"""

    name = "free"
    label = "自由工具循环"

    def run(self, task: TaskContext, callbacks: ExecutionCallbacks) -> AgentRunResult:
        result = callbacks.run_loop(task.goal_for_loop)
        all_steps = list(getattr(result, "steps", []) or [])
        if (
            task.has_simple_agent
            and not task.cancelled
            and getattr(result, "stopped_reason", "") == "completed"
            and str(getattr(result, "final_answer", "") or "").strip()
            and int(callbacks.delegation_count() or 0) == 0
        ):
            main_answer = str(result.final_answer or "").strip()
            base_request = (task.search_query or task.goal).strip()
            callbacks.emit_notice("主模型本轮没有主动调用子模型；应用自动调度子模型补位，再交给主模型整合。")
            if task.simple_role == "reviewer":
                subtask = (
                    "请复核主模型刚才的回答，找出事实错误、遗漏或没有依据的结论，并给出简短复核意见。\n"
                    f"用户请求：{base_request[:1600]}\n\n主模型回答：{main_answer[:2200]}"
                )
            else:
                subtask = (
                    "主模型刚才没有委派你。请独立完成你角色负责的部分，"
                    "给出可直接供主模型汇总的正文/要点；需要外部事实时请用 web_search 查证。\n"
                    f"用户请求：{base_request[:1800]}"
                )
                if task.workspace_dir:
                    subtask += f"\n当前工作区：{task.workspace_dir}"
            try:
                sub_result = callbacks.delegate(task.simple_role, subtask[:3900])
            except Exception as exc:  # noqa: BLE001
                sub_result = {"ok": False, "error": str(exc)}
            sub_text = str(sub_result.get("result") or "").strip()
            if sub_result.get("ok") and sub_text:
                synth = (
                    f"用户原始请求：{base_request[:1800]}\n\n"
                    f"【子模型返回结果】\n{sub_text[:3500]}\n\n"
                    f"【主模型刚才的回答】\n{main_answer[:1200]}\n\n"
                    "请作为主模型完成最终回答：整合子模型返回的关键内容，直接回应用户请求；"
                    "如果用户要文件，请确保生成或调用相应工具。不要只复述过程。"
                )
                if task.workspace_dir:
                    synth += (
                        f"\n工作区：{task.workspace_dir}。请用 write_file/make_presentation/"
                        "make_document 等工具真正生成用户要求的文件，完成后列出文件路径。"
                    )
                for index, item in enumerate(list(task.presearch.get("results") or [])[:3], 1):
                    if index == 1:
                        synth += "\n\n联网搜索资料（供参考，编号与子模型来源可能不同）："
                    synth += (
                        f"\n[{index}] {getattr(item, 'title', '')} — "
                        f"{str(getattr(item, 'snippet', ''))[:350]}"
                    )
                try:
                    second = callbacks.run_loop(synth)
                    if (
                        getattr(second, "stopped_reason", "") == "completed"
                        and str(getattr(second, "final_answer", "") or "").strip()
                    ):
                        all_steps.extend(list(getattr(second, "steps", []) or []))
                        result = second
                except Exception:
                    pass
        result.steps = all_steps
        return result


class LongformStrategy(ExecutionStrategy):
    name = "longform"
    label = "长文固定阶段机"

    def run(self, task: TaskContext, callbacks: ExecutionCallbacks) -> AgentRunResult:
        return callbacks.run_longform()


class PlainAnswerStrategy(ExecutionStrategy):
    """工具循环失败后的预搜索纯文本兜底；结果永远标 fallback。"""

    name = "plain"
    label = "预搜索降级回答"

    def __init__(self, previous: AgentRunResult):
        self.previous = previous

    @staticmethod
    def _bad_final(text: str) -> bool:
        value = (text or "").strip()
        return not value or looks_like_invalid_final(value)

    def run(self, task: TaskContext, callbacks: ExecutionCallbacks) -> AgentRunResult:
        previous = self.previous
        min_chars = _requested_min_chars(task.current_request)
        length_note = (
            f"用户要求篇幅不少于 {min_chars} 字，请尽量写完整，不要半途而废。\n"
            if min_chars else ""
        )
        prompt = (
            f"用户请求：{(task.search_query or task.goal)[:900]}\n\n"
            f"{str(task.presearch.get('context') or '')[:1000]}\n\n"
            f"{length_note}"
            "请直接用 Markdown 标题和要点写出给用户的最终回答，引用[编号]；"
            "不要调用工具，不要只重复搜索资料；不要输出 JSON、thought 或 tool_call；"
            "资料不足处不要编造。"
            + ("如果用户要求文章，请写成完整文章而不是提纲。" if min_chars else "")
        )
        try:
            raw_answer = callbacks.plain_answer(prompt, 2560 if min_chars else 1024)
            answer = extract_deliverable_text(raw_answer).strip()
        except Exception:
            return previous
        if answer and min_chars:
            for _ in range(2):
                if visible_char_count(answer) >= min_chars:
                    break
                remaining = min_chars - visible_char_count(answer)
                continuation = (
                    "请紧接着续写这篇文章，保持同一观点；不要重复开头或重新开始。\n"
                    f"当前约 {visible_char_count(answer)} 字，至少还需要 {remaining} 字。\n"
                    f"用户要求：{(task.search_query or task.goal)[:350]}\n\n"
                    f"已写内容最后部分：{answer[-700:]}\n\n请从断开处继续写。"
                )
                try:
                    part_raw = callbacks.plain_answer(
                        continuation, min(1536, max(512, remaining + 100))
                    )
                    part = extract_deliverable_text(part_raw).strip()
                except Exception:
                    break
                if not part or self._bad_final(part) or part in answer:
                    break
                answer = answer.rstrip() + "\n\n" + part
        if not answer or self._bad_final(answer):
            return previous
        callbacks.emit_notice(
            f"工具循环没有正常收尾（{getattr(previous, 'stopped_reason', '') or '回答无效'}）；"
            "应用已用预搜索资料直接整理最终回答，但任务未确认完成（标记 fallback），"
            "请检查结果和工作区文件。"
        )
        return AgentRunResult(
            final_answer=answer,
            steps=list(getattr(previous, "steps", []) or []),
            stopped_reason="fallback",
        )


class GuidedProjectStrategy(ExecutionStrategy):
    """小模型项目策略：模型生成内容，程序逐个写入并真实运行/验收。

    仅由路由器用于点名交付文件的项目任务，不是普通聊天或强模型的固定流水线。
    """

    name = "guided"
    label = "引导式项目执行"

    def __init__(self) -> None:
        self.steps: List[AgentStepTrace] = []
        self.generated: Dict[str, str] = {}
        self.run_outputs: Dict[str, str] = {}
        self.issues: List[str] = []
        self.review_ok = False
        self.review_error = ""

    def _notice(self, callbacks: ExecutionCallbacks, text: str) -> None:
        callbacks.emit_notice(text)

    def _plain(self, callbacks: ExecutionCallbacks, prompt: str, tokens: int) -> str:
        return callbacks.plain_answer(prompt, max(256, int(tokens))).strip()

    def _call_tool(
        self,
        callbacks: ExecutionCallbacks,
        name: str,
        args: Dict[str, Any],
        thought: str,
    ) -> Dict[str, Any]:
        started = time.monotonic()
        try:
            result = callbacks.execute_tool(name, args)
            if not isinstance(result, dict):
                result = {"ok": False, "error": "工具返回格式错误"}
        except Exception as exc:  # noqa: BLE001
            result = {"ok": False, "error": str(exc)}
        ok = bool(result.get("ok"))
        observation = str(result.get("result") if ok else result.get("error") or "")
        trace = AgentStepTrace(
            step_index=len(self.steps) + 1,
            thought=thought,
            tool_name=name,
            tool_args=args,
            observation=observation[:2000],
            ok=ok,
            duration_ms=round((time.monotonic() - started) * 1000.0, 2),
        )
        self.steps.append(trace)
        callbacks.emit_step(trace)
        return result

    @staticmethod
    def _code_from_answer(answer: str) -> str:
        raw = str(answer or "").strip()
        fence = re.search(r"```(?:python|py)?\s*([\s\S]*?)```", raw, re.IGNORECASE)
        if fence:
            raw = fence.group(1).strip()
        else:
            try:
                from perchlm.core.tool_agent import extract_json_object

                obj = extract_json_object(raw)
                if obj and isinstance(obj.get("content"), str):
                    raw = str(obj["content"]).strip()
            except Exception:
                pass
        if raw.lower().startswith("python\n"):
            raw = raw[7:].lstrip()
        return raw.strip() + "\n" if raw.strip() else ""

    @staticmethod
    def _valid_python(code: str) -> tuple[bool, str]:
        try:
            ast.parse(code)
            return True, ""
        except SyntaxError as exc:
            return False, f"第 {exc.lineno or '?'} 行：{exc.msg}"

    def _write(
        self,
        callbacks: ExecutionCallbacks,
        filename: str,
        content: str,
    ) -> bool:
        result = self._call_tool(
            callbacks,
            "write_file",
            {"path": filename, "content": content},
            f"写入 {filename}（引导式项目执行）",
        )
        if result.get("ok"):
            self.generated[filename] = content
            return True
        self.issues.append(f"{filename} 写入失败：{result.get('error') or '未知错误'}")
        return False

    def _read_generated(self, task: TaskContext, filename: str) -> str:
        if filename in self.generated:
            return self.generated[filename]
        try:
            path = Path(task.workspace_dir) / filename
            return path.read_text(encoding="utf-8", errors="replace")[:6000]
        except Exception:
            return ""

    def _review_facts(self, task: TaskContext, callbacks: ExecutionCallbacks) -> str:
        if not task.has_simple_agent or callbacks.delegation_count() > 0:
            self.review_ok = True
            return ""
        self._notice(callbacks, "引导式执行：先委派子模型复核事实，再逐个生成并验收文件。")
        delegate = callbacks.delegate_review or callbacks.delegate
        placeholders = {"最终正文", "最终回答", "最终答案", "简短思考", "一致", "复核一致"}
        for attempt in range(2):
            if attempt == 0:
                request = (
                    "只根据资料复核用户问题中的关键事实，用 2–5 行自然语言给出结论和来源编号；"
                    "没有证据就说无法确认，不要 JSON、工具协议或文件操作；"
                    "不得只回“最终正文/最终回答/一致”等占位词。\n"
                    f"用户问题：{task.current_request[:350]}\n\n"
                    f"资料：{str(task.presearch.get('context') or '')[:900]}"
                )
            else:
                request = (
                    "请直接复核，不要调用工具，不要只写占位词。按“结论：…；依据：[编号]”"
                    "写出资料中的具体人物/数字/日期；找不到的项写“未查到”。\n"
                    f"问题：{task.current_request[:260]}\n资料："
                    f"{str(task.presearch.get('context') or '')[:800]}"
                )
            try:
                result = delegate(task.simple_role, request[:2200])
            except Exception as exc:  # noqa: BLE001
                result = {"ok": False, "error": str(exc)}
            text = str(result.get("result") or "").strip()
            if result.get("ok") and len(text) >= 8 and text not in placeholders:
                self.review_ok = True
                return text
            self.review_error = str(
                result.get("error") or ("子模型只返回占位词，没有实际复核内容" if text else "子模型没有返回有效复核内容")
            )
        self._notice(
            callbacks,
            "子模型复核未成功（"
            + self.review_error[:220]
            + "）。"
            + (
                "本题要求子模型参与，因此本轮将标记 incomplete。"
                if task.requires_subagent
                else "主模型将只依据预搜索资料继续；缺失事实必须写“未查到”。"
            ),
        )
        return ""

    def _generate_json(
        self,
        task: TaskContext,
        callbacks: ExecutionCallbacks,
        filename: str,
        review: str,
    ) -> bool:
        error_note = ""
        for attempt in range(2):
            prompt = (
                "你是项目任务的事实抽取器。只依据给定资料填写事实，查不到写“未查到”，"
                "不得使用模型记忆补全。只输出一个合法 JSON 对象，不要 Markdown、解释或代码围栏。"
                "只写用户要求记录的事实和来源字段，不要写文件路径、代码或交付清单；"
                "优先扁平字段，来源用 sources 数组或 source 字符串，不要用嵌套对象凑结构。\n"
                f"目标文件：{filename}\n"
                f"用户请求：{task.current_request[:1400]}\n\n"
                f"联网资料：{str(task.presearch.get('context') or '')[:2400]}\n\n"
                f"子模型复核：{review[:400]}\n\n"
                f"{error_note}"
            )
            try:
                raw = self._plain(callbacks, prompt, min(1000, task.max_output_tokens or 1000))
                from perchlm.core.tool_agent import extract_json_object

                obj = extract_json_object(raw)
                if obj is not None:
                    content = json.dumps(obj, ensure_ascii=False, indent=2) + "\n"
                    return self._write(callbacks, filename, content)
                error_note = "上次输出不是合法 JSON 对象。这次只输出 JSON 本体，字段名用英文蛇形命名。\n"
            except Exception as exc:  # noqa: BLE001
                error_note = f"上次生成失败：{str(exc)[:180]}。这次只输出合法 JSON。\n"
        self.issues.append(f"{filename} 未生成合法 JSON")
        return False

    def _python_prompt(
        self,
        task: TaskContext,
        filename: str,
        review: str,
        error: str = "",
        previous_code: str = "",
    ) -> str:
        artifacts = "\n\n".join(
            f"【{name}】\n{self._read_generated(task, name)[:3500]}"
            for name in self.generated
            if name != filename
        )
        repair = ""
        if error:
            repair = (
                "上一版脚本没有成功，请修正后完整重写，不要重复同样的错误。\n"
                f"错误：{error[:800]}\n上一版代码：\n{previous_code[:2200]}\n"
            )
        if error:
            context_part = str(task.presearch.get("context") or "")[:250]
            review_part = review[:150]
            artifact_part = artifacts[:500]
            request_part = task.current_request[:1200]
        else:
            context_part = str(task.presearch.get("context") or "")[:800]
            review_part = review[:300]
            artifact_part = artifacts[:1600]
            request_part = task.current_request[:1600]
        return (
            "为本地项目编写一个可直接运行的 Python 脚本。只输出 Python 代码本体，"
            "不要 Markdown、JSON、解释或注释掉的整段替代实现。优先只用标准库；"
            "不要使用跨行单引号 f-string；需要多行文本用三引号或多次 print；不要删除旧文件。"
            "脚本只读取已有数据文件，不得重写 data.json 或捏造数据；写 README.md 等报告文件"
            "必须用写入模式 w，不要用追加模式 a，避免重复运行产生重复段落。"
            "若契约要求数量输出，按数据中对应字段的数组长度或非空字符串数量计算，不要数字典键数。\n"
            f"脚本文件名：{filename}\n用户请求：{request_part}\n\n"
            f"联网资料：{context_part}\n"
            f"子模型复核：{review_part}\n\n已生成文件：\n{artifact_part}\n\n{repair}"
        )

    @staticmethod
    def _scaffold(task: TaskContext) -> str:
        """JSON 数据 → 标准输出/Markdown 的通用受限标准库兜底骨架。

        只按数据字段通用遍历，不包含任何题材或字段名的硬编码；契约验收仍由
        DeliveryContract 统一完成，骨架本身没有验收豁免。
        """
        json_files = [n for n in task.required_files if n.lower().endswith(".json")]
        md_files = [n for n in task.required_files if n.lower().endswith(".md")]
        request = task.current_request
        if not json_files or not md_files or "打印" not in request:
            return ""
        json_name = json_files[0]
        md_name = md_files[0]
        lines = [
            "import json",
            "from pathlib import Path",
            "",
            "ROOT = Path(__file__).resolve().parent",
            f"data = json.loads((ROOT / {json_name!r}).read_text(encoding='utf-8'))",
            "lines = ['运行结果']",
            "if isinstance(data, dict):",
            "    for key, value in data.items():",
            "        if isinstance(value, (list, tuple)):",
            "            value = '、'.join(str(item) for item in value)",
            "        lines.append(str(key) + '：' + str(value))",
            "    for key, value in data.items():",
            "        if isinstance(value, (list, tuple, dict)):",
            "            lines.append(str(key) + '数量：' + str(len(value)))",
            "else:",
            "    lines.append(str(data))",
            "text = '\\n'.join(lines)",
            "print(text)",
            f"(ROOT / {md_name!r}).write_text('# 运行结果\\n\\n' + text + '\\n', encoding='utf-8')",
            "",
        ]
        return "\n".join(lines)

    def _generate_python(
        self,
        task: TaskContext,
        callbacks: ExecutionCallbacks,
        filename: str,
        review: str,
    ) -> bool:
        code = ""
        error = ""
        for _attempt in range(2):
            prompt = self._python_prompt(task, filename, review, error, code)
            try:
                code = self._code_from_answer(
                    self._plain(callbacks, prompt, min(1800, task.max_output_tokens or 1800))
                )
            except Exception as exc:  # noqa: BLE001
                error = str(exc)
                continue
            valid, syntax_error = self._valid_python(code)
            if not valid:
                error = "Python 语法错误：" + syntax_error
                continue
            if not self._write(callbacks, filename, code):
                return False
            result = self._call_tool(
                callbacks,
                "run_python_file",
                {"path": filename},
                f"运行 {filename} 并检查退出码",
            )
            if result.get("ok"):
                output = str(result.get("result") or "")
                self.run_outputs[filename] = output
                return True
            error = str(result.get("error") or "脚本运行失败")
        scaffold = self._scaffold(task)
        if scaffold:
            self._notice(callbacks, "模型生成的脚本两次未跑通，使用受限标准库骨架做最后一次真实运行。")
            if self._write(callbacks, filename, scaffold):
                result = self._call_tool(
                    callbacks,
                    "run_python_file",
                    {"path": filename},
                    f"运行 {filename} 的标准库兜底骨架",
                )
                if result.get("ok"):
                    output = str(result.get("result") or "")
                    self.run_outputs[filename] = output
                    return True
                else:
                    error = str(result.get("error") or error)
        self.issues.append(f"{filename} 未成功运行：{error[:500]}")
        return False

    def _generate_text(
        self,
        task: TaskContext,
        callbacks: ExecutionCallbacks,
        filename: str,
        review: str,
    ) -> bool:
        # 脚本可能已生成 README；若本轮已经变化，不重复覆盖模型的运行结果。
        path = Path(task.workspace_dir) / filename
        old = task.workspace_before.get(filename)
        if path.is_file() and (
            old is None
            or int(path.stat().st_mtime_ns) != int(old[0])
            or int(path.stat().st_size) != int(old[1])
        ):
            existing = self._read_generated(task, filename)
            if (
                filename.lower().endswith(".md")
                and "运行结果" in task.current_request
                and "运行结果" not in existing
            ):
                return self._write(callbacks, filename, "# 运行结果\n\n" + existing)
            self.generated[filename] = existing
            return True
        artifacts = "\n\n".join(
            f"【{name}】\n{content[:2800]}" for name, content in self.generated.items()
        )
        outputs = "\n\n".join(
            f"【{name} 真实运行输出】\n{output[:2200]}" for name, output in self.run_outputs.items()
        )
        prompt = (
            f"根据用户请求和已生成的真实文件，编写 {filename} 的最终内容。"
            "只输出文件正文，不要 JSON 协议、工具调用或解释。查不到的事实写“未查到”，"
            "不要覆盖或删除其他文件。\n"
            f"用户请求：{task.current_request[:1200]}\n子模型复核：{review[:200]}\n\n"
            f"已生成文件：\n{artifacts[:1600]}\n\n{outputs[:1200]}"
        )
        try:
            text = extract_deliverable_text(
                self._plain(callbacks, prompt, min(1400, task.max_output_tokens or 1400))
            ).strip()
        except Exception:
            text = ""
        if not text and filename.lower().endswith(".md"):
            # Markdown 运行记录可以安全地由真实产物组成，不需要模型再编一遍。
            body = outputs or artifacts
            if body:
                text = "# 运行结果\n\n```text\n" + body[:6000] + "\n```\n"
        if not text:
            self.issues.append(f"{filename} 未生成有效正文")
            return False
        if (
            filename.lower().endswith(".md")
            and "运行结果" in task.current_request
            and "运行结果" not in text
        ):
            text = "# 运行结果\n\n" + text
        return self._write(callbacks, filename, text)

    steps: Any = ()
    label = "研究/JSON/脚本/报告配方"

    @classmethod
    def supports(cls, task: TaskContext, contract: Any) -> tuple[bool, str]:
        files = contract.artifact_paths if hasattr(contract, "artifact_paths") else []
        kinds = {a["kind"] for a in contract.artifacts} if hasattr(contract, "artifacts") else set()
        has_json = "json" in kinds
        has_python = "python" in kinds
        has_text = bool(kinds & {"markdown", "text"})
        if not (task.workspace_dir and files and len(files) >= 2 and has_json and has_python and has_text):
            return False, "research_report_shape_not_matched"
        if re.search(r"修改|编辑|修复|改动|edit|fix", task.current_request, re.IGNORECASE):
            return False, "edit_existing_preferred"
        return True, "research_report_shape"

    def repair(
        self,
        task: TaskContext,
        callbacks: ExecutionCallbacks,
        failed_checks: Sequence[Dict[str, Any]],
        contract: Any,
    ) -> Optional[AgentRunResult]:
        """定向修复：仅重写失败检查对应的产物，已通过且哈希未变的产物不重写。"""
        targets = sorted({
            str(c.get("repair_target") or c.get("artifact") or "")
            for c in failed_checks if c.get("severity") == "hard"
        })
        targets = [t for t in targets if t and t in contract.artifact_paths]
        if not targets:
            return None
        failures = "\n".join(
            f"- {c.get('id')} [{c.get('type')}] {c.get('evidence')}"
            for c in failed_checks if c.get("severity") == "hard"
        )
        review = "定向修复，只依据已生成产物，不引入未核实事实。"
        traces: List[AgentStepTrace] = []
        for target in targets:
            ext = Path(target).suffix.lower()
            artifacts = "\n\n".join(
                f"【{name}】\n{self._read_generated(task, name)[:2400]}"
                for name in contract.artifact_paths if name != target
            )
            prompt = (
                "定向修复：只重写以下指定文件，不要修改任何其他已通过产物。\n"
                f"失败检查：{failures}\n"
                f"用户请求：{task.current_request[:1400]}\n"
                f"已生成文件：\n{artifacts[:1800]}\n"
                f"目标文件：{target}\n"
            )
            if ext == ".py":
                prompt += "编写一个可直接运行的 Python 脚本，只输出 Python 代码本体，不要解释或围栏。\n"
                code_candidates = []
                for _ in range(2):
                    try:
                        raw = self._plain(callbacks, prompt + (f"上一版错误：{self.issues[-1]}\n" if self.issues else ""), min(1800, task.max_output_tokens or 1800))
                    except Exception:
                        raw = ""
                    code = self._code_from_answer(raw)
                    valid, syntax_error = self._valid_python(code)
                    if valid and code:
                        code_candidates.append(code)
                        break
                    self.issues.append("Python 语法错误：" + syntax_error)
                if not code_candidates:
                    return None
                code = code_candidates[0]
                if not self._write(callbacks, target, code):
                    return None
                run = self._call_tool(callbacks, "run_python_file", {"path": target}, f"定向修复后运行 {target}")
                if not run.get("ok"):
                    return None
                self.run_outputs[target] = str(run.get("result") or "")
                traces.extend(self.steps[-2:])
                continue
            if ext == ".json":
                prompt += "只输出一个合法 JSON 对象，不要解释或围栏。\n"
                try:
                    raw = self._plain(callbacks, prompt, min(1000, task.max_output_tokens or 1000))
                    from perchlm.core.tool_agent import extract_json_object
                    obj = extract_json_object(raw)
                except Exception:
                    obj = None
                if obj is None or not self._write(callbacks, target, json.dumps(obj, ensure_ascii=False, indent=2) + "\n"):
                    return None
                traces.extend(self.steps[-1:])
                continue
            prompt += "只输出文件正文，不要解释或围栏。\n"
            try:
                text = extract_deliverable_text(self._plain(callbacks, prompt, min(1400, task.max_output_tokens or 1400))).strip()
            except Exception:
                text = ""
            if not text or not self._write(callbacks, target, text):
                return None
            traces.extend(self.steps[-1:])
        return AgentRunResult(final_answer="定向修复已尝试", steps=traces, stopped_reason="repaired")

    def run(self, task: TaskContext, callbacks: ExecutionCallbacks) -> AgentRunResult:
        self.steps = []
        self.generated = {}
        self.run_outputs = {}
        self.issues = []
        review = self._review_facts(task, callbacks)
        if task.requires_subagent and not self.review_ok:
            detail = "子模型复核未成功：" + self.review_error
            result = AgentRunResult(
                final_answer="本轮项目任务未完成：" + detail,
                steps=self.steps,
                stopped_reason="incomplete",
            )
            result.deliverable_detail = detail
            return result
        if task.cancelled:
            return AgentRunResult(final_answer="已根据用户指令中止任务。", steps=self.steps, stopped_reason="aborted")
        ordered = sorted(
            task.required_files,
            key=lambda name: (0 if name.lower().endswith(".json") else 1 if name.lower().endswith(".py") else 2),
        )
        for filename in ordered:
            if task.cancelled:
                return AgentRunResult(final_answer="已根据用户指令中止任务。", steps=self.steps, stopped_reason="aborted")
            lower = filename.lower()
            if lower.endswith(".json"):
                ok = self._generate_json(task, callbacks, filename, review)
                if not ok:
                    break  # 防止后续脚本继续读取上一轮旧 JSON，造成事实串题。
            elif lower.endswith(".py"):
                ok = self._generate_python(task, callbacks, filename, review)
            else:
                ok = self._generate_text(task, callbacks, filename, review)
            if not ok and not lower.endswith(".json"):
                # 其他文件失败也停止；最终由总控如实标 incomplete。
                break
        completed = not self.issues and len(self.generated) >= len(task.required_files)
        paths = [str((Path(task.workspace_dir) / name).resolve()) for name in task.required_files]
        if completed:
            answer_lines = ["项目文件已生成并验收（引导式项目执行）："]
            for name, path in zip(task.required_files, paths):
                suffix = "（已真实运行，exit_code=0）" if name in self.run_outputs else ""
                answer_lines.append(f"- {path}{suffix}")
            answer = "\n".join(answer_lines)
            reason = "completed"
        else:
            detail = "；".join(self.issues) or "交付文件未全部完成"
            done = [str((Path(task.workspace_dir) / name).resolve()) for name in self.generated]
            answer = "本轮项目任务未完成：" + detail
            if done:
                answer += "\n已写入/更新：\n" + "\n".join("- " + item for item in done)
            reason = "incomplete"
        result = AgentRunResult(final_answer=answer, steps=self.steps, stopped_reason=reason)
        result.deliverable_detail = "；".join(self.issues)
        return result


def _requested_min_chars(text: str) -> int:
    match = re.search(r"(?:不少于|至少|不低于)\s*(\d+)\s*字|(\d+)\s*字以上", text or "")
    if not match:
        return 0
    try:
        return int(match.group(1) or match.group(2) or 0)
    except Exception:
        return 0


def _bad_final(text: str) -> bool:
    value = (text or "").strip()
    if not value:
        return True
    if value.startswith(("长文工作流未通过验收", "文件生成前验收失败", "生成文件验收失败")):
        return True
    return looks_like_invalid_final(value)




class RunOrchestrator:
    """状态机推进 + 路由 + 契约/台账/暂存/定向修复；不承载题材硬编码验收。

    三层分工：
    - ExecutionPolicy：由实测能力画像 + 任务风险决定（程序定，用户可覆盖）；
    - TaskRecipe：由注册表选择任务形状 DAG（新增形状 = 注册 recipe）；
    - DeliveryContract：确定性解析 + 六种受控检查，程序信任根。
    """

    def __init__(
        self,
        task: TaskContext,
        callbacks: ExecutionCallbacks,
        *,
        app_home: Optional[Any] = None,
        run_dir: Optional[Any] = None,
        source_ids: Optional[Sequence[str]] = None,
    ) -> None:
        self.task = task
        self.callbacks = callbacks
        self.app_home = app_home
        self.run_dir = run_dir
        from perchlm.core.delivery_contract import extract_contract
        from perchlm.core.diagnostics import new_run_id

        self.run_id = new_run_id()
        ids = list(source_ids) if source_ids is not None else list(task.source_ids or [])
        self.contract = extract_contract(
            task.current_request,
            source_ids=ids,
            explicit=task.contract_override,
        )
        self.source_ids = ids
        self.policy: Any = None
        self.staging: Any = None
        self.active_callbacks: Optional[ExecutionCallbacks] = None
        self.active_workspace_dir: str = ""
        self.check_results: List[Dict[str, Any]] = []
        self.manifest: Optional[Dict[str, Any]] = None

    @staticmethod
    def _register_recipes() -> None:
        from perchlm.core.recipes import (
            RECIPES, DataSummaryRecipe, EditExistingRecipe,
        )

        RECIPES.register(GuidedProjectStrategy)
        RECIPES.register(EditExistingRecipe)
        RECIPES.register(DataSummaryRecipe)

    def _policy(self) -> Any:
        from perchlm.core.execution_policy import build_policy

        return build_policy(
            self.task,
            capability=self.task.capability_profile,
            user_override=self.task.policy_override,
        )

    def choose_strategy(self) -> tuple[ExecutionStrategy, str]:
        self._register_recipes()
        from perchlm.core.recipes import RECIPES

        task = self.task
        policy = self.policy or self._policy()
        self.policy = policy
        if task.longform:
            return LongformStrategy(), "长文/报告/PPT 使用固定阶段机(recipe:longform)"
        mode = str(task.execution_mode or "auto").strip().lower()
        if mode in {"guided", "分步", "引导"}:
            if task.guided_supported:
                return GuidedProjectStrategy(), "用户手动选择分步执行(recipe:research_report)"
            self.callbacks.emit_notice("当前任务不适合分步项目策略，已回退到自由工具循环。")
            return FreeAgentStrategy(), "manual_recipe_unsupported:回退自由循环"
        if mode in {"free", "自由"}:
            return FreeAgentStrategy(), "user_override:free"
        # 强模型（实测画像 strong 或声明 >8B）保留完全自由自主
        if policy.capability_tier == "strong" or (
            not task.capability_profile and task.model_profile.parameter_billions > 8.0
        ):
            return FreeAgentStrategy(), "auto_route:strong_model_free_autonomy"
        recipe, reason = RECIPES.select(task, self.contract)
        if recipe is not None:
            return recipe, f"auto_route:recipe={recipe.name}:{reason}"
        return FreeAgentStrategy(), f"auto_route:no_supported_recipe({reason}):free_with_contract"

    def _needs_plain(self, result: AgentRunResult) -> bool:
        reason = str(getattr(result, "stopped_reason", "") or "")
        answer = str(getattr(result, "final_answer", "") or "").strip()
        min_chars = _requested_min_chars(self.task.current_request)
        too_short = bool(min_chars and visible_char_count(answer) < max(300, int(min_chars * 0.8)))
        return bool(
            not self.task.cancelled
            and self.task.presearch.get("results")
            and (
                reason in {"error", "repeated_tool_call", "max_steps"}
                or _bad_final(answer)
                or too_short
            )
        )

    def _staging_callbacks(self, session: Any) -> ExecutionCallbacks:
        """把工作区工具调用重定向到暂存区，同时记账。"""
        staging_map = {tool.name: tool for tool in session.tools()}
        original_execute = self.callbacks.execute_tool

        def execute(name: str, args: Dict[str, Any]) -> Dict[str, Any]:
            if name in staging_map:
                from perchlm.core.tool_agent import execute_agent_tool

                return execute_agent_tool(list(staging_map.values()), name, args)
            return original_execute(name, args)

        return ExecutionCallbacks(
            run_loop=self.callbacks.run_loop,
            run_longform=self.callbacks.run_longform,
            plain_answer=self.callbacks.plain_answer,
            execute_tool=execute,
            delegate=self.callbacks.delegate,
            delegation_count=self.callbacks.delegation_count,
            emit_step=self.callbacks.emit_step,
            emit_notice=self.callbacks.emit_notice,
            delegate_review=self.callbacks.delegate_review,
        )

    @staticmethod
    def _failed_summary(checks: Sequence[Dict[str, Any]]) -> str:
        return "；".join(
            f"{c['id']}[{c['type']}]={c['evidence']}"
            for c in checks if c.get("severity") == "hard" and not c.get("passed")
        )

    @staticmethod
    def _reason_codes(checks: Sequence[Dict[str, Any]], strategy_name: str) -> List[str]:
        codes: List[str] = []
        for check in checks:
            if check.get("severity") != "hard" or check.get("passed"):
                continue
            evidence = str(check.get("evidence") or "")
            if evidence.startswith("unintended_changes"):
                codes.append("unintended_changes")
            elif evidence.startswith("json_invalid"):
                codes.append("json_invalid")
            elif check["type"] in {"stdout_contains_ref", "stdout_number_equals"}:
                codes.append("stdout_contract_failed")
            elif check["type"] == "citations_resolve":
                codes.append("citations_unresolved")
            elif evidence.startswith("artifact_missing"):
                codes.append("artifact_missing")
            else:
                codes.append(f"contract_failed:{check['type']}")
        if strategy_name == "guided" and not any(c.startswith("contract_failed") for c in codes):
            pass
        return list(dict.fromkeys(codes))

    def _evaluate(self, session: Any, steps: Sequence[Any]) -> List[Dict[str, Any]]:
        from perchlm.core.delivery_contract import evaluate_contract

        return evaluate_contract(
            self.contract,
            session.staging,
            ledger_paths=session.ledger.paths(),
            staging_extra_paths=session.staging_extra_paths(self.contract.artifact_paths),
            steps=steps,
            valid_source_ids=self.source_ids,
        )

    def _directed_repair(
        self,
        strategy: ExecutionStrategy,
        task: TaskContext,
        callbacks: ExecutionCallbacks,
        failed: Sequence[Dict[str, Any]],
    ) -> Optional[AgentRunResult]:
        """只针对失败项修复；已通过且哈希未变的产物不得重写。"""
        repair = getattr(strategy, "repair", None)
        if callable(repair):
            try:
                return repair(task, callbacks, failed, self.contract)
            except Exception:
                return None
        if isinstance(strategy, FreeAgentStrategy):
            targets = sorted({
                str(c.get("repair_target") or c.get("artifact") or "")
                for c in failed if c.get("severity") == "hard"
            })
            fail_lines = "\n".join(
                f"- {c['id']}[{c['type']}] {c['evidence']}（依据：{c['source_span'][:120]}）"
                for c in failed if c.get("severity") == "hard"
            )
            prompt = (
                "应用的工作区交付检查发现上一轮没有完成任务。以下仅修复失败检查对应的产物，"
                "已通过且哈希未变的产物不得重写。\n"
                f"失败检查：\n{fail_lines}\n"
                f"需补齐/修复的契约产物：{'、'.join(targets) or '用户点名的文件'}\n"
                "请自己用 list_workspace / read_file 查看已有文件，再用 write_file 补写缺失或本轮未更新的文件；"
                "需要脚本就用 run_python_file 真正运行并确认 exit_code=0，输出满足失败检查要求；"
                "完成后列出创建/更新的文件路径。\n"
                "写文件和运行脚本请由你直接用工具完成，不要再委派给子模型；不要删除用户旧文件。\n"
                "用户原始请求：\n" + str(task.current_request)
            )
            try:
                return callbacks.run_loop(prompt)
            except Exception:
                return None
        return None

    def run(self) -> AgentRunResult:
        import tempfile
        import time
        from pathlib import Path as _Path

        from perchlm.core.delivery_contract import hard_checks_passed
        from perchlm.core.run_manifest import build_run_manifest, write_run_manifest, write_sanitized_manifest
        from perchlm.core.staging import StagingSession

        started = time.monotonic()
        task = self.task
        strategy, route_reason = self.choose_strategy()
        policy = self.policy
        self.callbacks.emit_notice(f"执行方式：{strategy.label}（{route_reason}）。")
        notices = [
            "安全告知：脚本以当前 Windows 账户权限运行在独立暂存区，暂存区不是操作系统级沙箱。",
            "自动运行仅允许 import 白名单内的标准库脚本；超出白名单需查看 diff/哈希并确认。",
        ]

        session = None
        saved_workspace_dir = task.workspace_dir
        saved_workspace_before = task.workspace_before
        effective_callbacks = self.callbacks
        self.active_callbacks = effective_callbacks
        if task.workspace_dir:
            if self.run_dir is not None:
                run_dir = _Path(self.run_dir)
            elif self.app_home is not None:
                # 正式运行时写入 app_home（默认 ~/.perchlm/runs/<run_id>），
                # 让 UI/诊断/复盘能长期找到契约、台账和检查证据；只有未提供
                # app_home 的单元测试才退化到临时目录。
                run_dir = _Path(self.app_home) / "runs" / self.run_id
            else:
                run_dir = _Path(tempfile.mkdtemp(prefix="perchlm_run_"))
            session = StagingSession(
                self.run_id,
                task.workspace_dir,
                app_home=self.app_home,
                run_dir=run_dir,
                auto_import_whitelist=bool(getattr(policy, "auto_run_scripts", True)),
            )
            effective_callbacks = self._staging_callbacks(session)
            self.active_callbacks = effective_callbacks
            self.staging = session
            self.active_workspace_dir = str(session.staging)
            task.workspace_dir = str(session.staging)
            task.workspace_before = dict(session.input_baseline)

        status = "incomplete"
        commit_report = None
        repair_attempts: List[Dict[str, Any]] = []
        try:
            result = strategy.run(task, effective_callbacks)
            if isinstance(strategy, FreeAgentStrategy) and self._needs_plain(result):
                fallback = PlainAnswerStrategy(result).run(task, effective_callbacks)
                if getattr(fallback, "stopped_reason", "") == "fallback":
                    result = fallback

            all_steps = list(getattr(result, "steps", []) or [])
            if session is not None and not task.cancelled:
                # 长文成功后会由工作台按正文自动生成带时间戳的 docx/pptx/md 文件。
                # 文件名在运行前无法由请求确定性得知，但它是阶段机自己登记的
                # 已知产物（writer_step=longform_workflow），应纳入本轮契约白名单；
                # 否则 no_unintended_changes 会把成功生成的文件误判成额外改动。
                if isinstance(strategy, LongformStrategy):
                    from perchlm.core.delivery_contract import artifact_kind
                    known = set(self.contract.artifact_paths)
                    for entry in session.ledger.entries:
                        path_name = str(entry.get("path") or "")
                        if (
                            entry.get("writer_step") == "longform_workflow"
                            and path_name
                            and path_name not in known
                        ):
                            self.contract.artifacts.append(
                                {"path": path_name, "kind": artifact_kind(path_name)}
                            )
                            known.add(path_name)
                checks = self._evaluate(session, all_steps)
                self.check_results = checks
                strategy_detail = str(getattr(result, "deliverable_detail", "") or "")
                # 结构型失败（必需子模型不可用）不能靠契约定向修复“补”成 completed。
                blocking_structural_failure = bool(
                    task.requires_subagent and "子模型复核未成功" in strategy_detail
                )
                attempts = 0 if blocking_structural_failure else max(0, int(getattr(policy, "max_retries", 1) or 0))
                while not hard_checks_passed(checks) and attempts > 0:
                    attempts -= 1
                    failed = [c for c in checks if c.get("severity") == "hard" and not c.get("passed")]
                    passed_hashes = {
                        entry["path"]: entry["sha256"]
                        for entry in session.ledger.entries
                        if entry["path"] in self.contract.artifact_paths
                        and all(
                            c.get("artifact") != entry["path"] for c in failed
                        )
                    }
                    notice = "工作区交付检查未通过（" + self._failed_summary(failed) + "）；仅针对失败检查定向修复。"
                    self.callbacks.emit_notice(notice)
                    repaired = self._directed_repair(strategy, task, effective_callbacks, failed)
                    if repaired is not None:
                        all_steps.extend(list(getattr(repaired, "steps", []) or []))
                    new_checks = self._evaluate(session, all_steps)
                    rewritten = [
                        entry["path"] for entry in session.ledger.entries
                        if entry["path"] in passed_hashes and passed_hashes[entry["path"]] != entry["sha256"]
                    ]
                    repair_attempts.append({
                        "attempt": len(repair_attempts) + 1,
                        "failed_check_ids": [c["id"] for c in failed],
                        "rewritten_passed_artifacts": rewritten,
                        "passed_after_repair": hard_checks_passed(new_checks),
                    })
                    if rewritten:
                        for c in new_checks:
                            if c["type"] == "no_unintended_changes":
                                c["passed"] = False
                                c["evidence"] = "repaired_passed_artifact_rewritten:" + ",".join(rewritten)
                    checks = new_checks
                    self.check_results = checks

                reason_codes = self._reason_codes(checks, strategy.name)
                if blocking_structural_failure:
                    reason_codes = ["subagent_required_failed"] + reason_codes
                strategy_reason = str(getattr(result, "stopped_reason", "") or "")
                # 只有策略自身成功（completed）且硬契约通过才允许提交。长文阶段机
                # 返回 error、自由循环 fallback 等非成功终态时，不能因为“没有点名
                # 契约产物/no_unintended_changes 通过”就被外层改写成 completed。
                if (
                    strategy_reason == "completed"
                    and hard_checks_passed(checks)
                    and not blocking_structural_failure
                ):
                    commit_report = session.commit(self.contract.artifact_paths)
                    result.stopped_reason = "completed"
                    status = "completed"
                    self.callbacks.emit_notice("契约检查全部通过，已提交契约内产物到工作区。")
                elif strategy_reason == "aborted":
                    status = "aborted"
                    result.stopped_reason = "aborted"
                    reason_codes = ["aborted"]
                    self.callbacks.emit_notice("任务已中止，本轮暂存产物未提交，正式工作区零修改。")
                else:
                    result.stopped_reason = "incomplete"
                    status = "incomplete"
                    strategy_detail = str(getattr(result, "deliverable_detail", "") or "").strip()
                    if strategy_reason != "completed" and not strategy_detail:
                        # 长文阶段机等策略的结构性失败原因写在 final_answer；保留给用户，
                        # 不能把最终回答误报成“无效 JSON/工具调用文本”。
                        strategy_detail = str(getattr(result, "final_answer", "") or "").strip()
                    parts = [p for p in (strategy_detail, self._failed_summary(checks)) if p]
                    detail = "；".join(parts) or "交付契约未通过"
                    result.deliverable_detail = detail
                    self.callbacks.emit_notice(
                        f"任务未通过最终验收：{detail}。任务标记 incomplete，正式工作区零修改；"
                        f"暂存路径：{session.staging}"
                    )
            else:
                status = str(getattr(result, "stopped_reason", "") or "error")
                reason_codes = [status] if status != "completed" else []
                if session is None and status == "completed" and self.contract.artifact_paths:
                    status = "incomplete"
                    result.stopped_reason = "incomplete"
                    reason_codes = ["no_workspace_staging"]
        finally:
            task.workspace_dir = saved_workspace_dir
            task.workspace_before = saved_workspace_before

        all_steps = list(getattr(result, "steps", []) or [])
        result.steps = all_steps
        result.execution_strategy = strategy.name
        result.route_reason = route_reason
        if not hasattr(result, "deliverable_detail"):
            result.deliverable_detail = ""
        if session is not None and session.pending_confirmations:
            notices.append(f"有 {len(session.pending_confirmations)} 个脚本超出 import 白名单，已阻止自动执行。")

        model_info = {
            "model_name": task.model_profile.model_name,
            "family": task.model_profile.family,
            "parameter_billions": task.model_profile.parameter_billions,
            "context_length": task.model_profile.context_length,
            "temperature": None,
            "top_p": None,
            "file_hash": None,
            "quant": None,
        }
        elapsed = round((time.monotonic() - started) * 1000.0, 1)
        self.manifest = build_run_manifest(
            run_id=self.run_id,
            contract=self.contract,
            ledger=session.ledger.as_list() if session else [],
            checks=self.check_results,
            status=status,
            reason_codes=reason_codes,
            strategy=getattr(strategy, "label", strategy.name),
            policy=policy.to_dict() if hasattr(policy, "to_dict") else {},
            model=model_info,
            route_reason=route_reason,
            staging_dir=str(session.staging) if session else "",
            workspace_dir=str(saved_workspace_dir),
            commit_report=commit_report,
            repair_attempts=repair_attempts,
            timing={"elapsed_ms": elapsed},
            security_notices=notices,
        )
        if session is not None:
            write_run_manifest(session.run_dir, self.manifest)
            write_sanitized_manifest(session.run_dir, self.manifest)
            result.run_manifest_path = str(session.run_dir / "run_manifest.json")
            result.run_id = self.run_id
            result.contract = self.contract.to_dict()
            result.checks = self.check_results
            result.staging_dir = str(session.staging)
        return result
