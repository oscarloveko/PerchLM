"""TaskRecipe DAG 注册与任务形状实现（任务书目标 B）。

Orchestrator 只做状态机推进，新增任务形状 = 注册新 recipe，不改 orchestrator if/elif。
Recipe 声明 DAG 步骤（inputs/outputs/checks），模型只填内容/代码/事实。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple, Type

from extensions.agent.loop import AgentRunResult, AgentStepTrace
from perchlm.core.agent_execution import (
    ExecutionCallbacks,
    ExecutionStrategy,
    TaskContext,
)
from perchlm.core.delivery_contract import DeliveryContract, artifact_kind
from perchlm.core.workspace_acceptance import requested_workspace_files


@dataclass(frozen=True)
class RecipeStep:
    name: str
    kind: str  # review | json | python | text | markdown | office | diff | verify
    inputs: Tuple[str, ...] = ()
    outputs: Tuple[str, ...] = ()
    checks: Tuple[str, ...] = ()


class TaskRecipe(ExecutionStrategy):
    """DAG 步骤由 recipe 声明；执行体由具体 recipe 实现。"""

    steps: Tuple[RecipeStep, ...] = ()
    label: str = "任务配方"
    name: str = "recipe"

    @classmethod
    def supports(cls, task: TaskContext, contract: DeliveryContract) -> Tuple[bool, str]:
        return False, "recipe_not_applicable"

    def repair(
        self,
        task: TaskContext,
        callbacks: ExecutionCallbacks,
        failed_checks: Sequence[Dict[str, Any]],
        contract: DeliveryContract,
    ) -> Optional[AgentRunResult]:
        """定向修复：只重跑失败检查对应的步骤/产物；返回 None 表示无法修复。"""
        targets = sorted({
            str(c.get("repair_target") or c.get("artifact") or "")
            for c in failed_checks if c.get("severity") == "hard"
        })
        targets = [t for t in targets if t]
        if not targets:
            return None
        failures = "\n".join(
            f"- {c.get('id')} [{c.get('type')}] {c.get('evidence')}（依据：{c.get('source_span', '')[:100]}）"
            for c in failed_checks if c.get("severity") == "hard"
        )
        results: List[AgentStepTrace] = []
        for target in targets:
            ext = Path(target).suffix.lower()
            artifacts = "\n\n".join(
                f"【{name}】\n{self._read_file(task, callbacks, name)[:2000]}"
                for name in contract.artifact_paths if name != target
            )
            prompt = (
                f"定向修复：只重写 {target}，不得修改其他已通过产物。\n"
                f"失败检查：\n{failures}\n"
                f"用户原始请求：{task.current_request[:1200]}\n"
                f"已有产物：\n{artifacts[:1400]}\n"
            )
            if ext == ".py":
                prompt += "只输出完整 Python 代码本体，不要解释或 Markdown 围栏。"
            elif ext == ".json":
                prompt += "只输出一个合法 JSON 对象，不要解释或 Markdown 围栏。"
            else:
                prompt += "只输出文件正文，不要解释。"
            try:
                raw = str(callbacks.plain_answer(prompt, min(1800, task.max_output_tokens or 1800)) or "").strip()
            except Exception:
                return None
            content = self._extract_content(raw, ext)
            if not content:
                return None
            started = __import__("time").monotonic()
            call = callbacks.execute_tool("write_file", {"path": target, "content": content})
            ok = bool(isinstance(call, dict) and call.get("ok"))
            results.append(AgentStepTrace(
                step_index=len(results) + 1,
                thought=f"定向修复 {target}",
                tool_name="write_file",
                tool_args={"path": target},
                observation=str(call.get("result") or call.get("error") or "")[:2000] if isinstance(call, dict) else "",
                ok=ok,
                duration_ms=round((__import__("time").monotonic() - started) * 1000.0, 2),
            ))
            if not ok:
                return None
            if ext == ".py":
                started = __import__("time").monotonic()
                run = callbacks.execute_tool("run_python_file", {"path": target})
                run_ok = bool(isinstance(run, dict) and run.get("ok"))
                results.append(AgentStepTrace(
                    step_index=len(results) + 1,
                    thought=f"定向修复后重新运行 {target}",
                    tool_name="run_python_file",
                    tool_args={"path": target},
                    observation=str(run.get("result") or run.get("error") or "")[:2000] if isinstance(run, dict) else "",
                    ok=run_ok,
                    duration_ms=round((__import__("time").monotonic() - started) * 1000.0, 2),
                ))
                if not run_ok:
                    return None
        return AgentRunResult(final_answer="定向修复已尝试", steps=results, stopped_reason="repaired")

    @staticmethod
    def _read_file(task: TaskContext, callbacks: ExecutionCallbacks, name: str) -> str:
        try:
            result = callbacks.execute_tool("read_file", {"path": name})
            if isinstance(result, dict) and result.get("ok"):
                return str(result.get("result") or "")
        except Exception:
            pass
        try:
            return (Path(task.workspace_dir) / name).read_text(encoding="utf-8", errors="replace")
        except Exception:
            return ""

    @staticmethod
    def _extract_content(raw: str, ext: str) -> str:
        text = str(raw or "").strip()
        fence = re.search(r"```(?:python|py|json|md|markdown)?\s*([\s\S]*?)```", text, re.IGNORECASE)
        if fence:
            text = fence.group(1).strip()
        if ext == ".json":
            import json
            try:
                obj = json.loads(text)
                return json.dumps(obj, ensure_ascii=False, indent=2) + "\n"
            except Exception:
                return ""
        return text + "\n" if ext == ".py" else text


class EditExistingRecipe(TaskRecipe):
    """读取已有文件 -> 修改 -> 运行/验收 diff，不要求固定 JSON 顺序。"""

    name = "edit_existing"
    label = "修改已有文件配方"
    steps = (
        RecipeStep("inspect", "diff", inputs=(), outputs=(), checks=("no_unintended_changes",)),
        RecipeStep("modify", "text", inputs=(), outputs=(), checks=("no_unintended_changes",)),
        RecipeStep("verify", "python", inputs=(), outputs=(), checks=("no_unintended_changes",)),
    )

    @classmethod
    def supports(cls, task: TaskContext, contract: DeliveryContract) -> Tuple[bool, str]:
        request = task.current_request or ""
        if not re.search(r"修改|编辑|修复|更新|改动|edit|fix|update", request, re.IGNORECASE):
            return False, "no_edit_intent"
        files = contract.artifact_paths
        if not files:
            return False, "no_target_files"
        root = Path(task.workspace_dir or "")
        existing = [name for name in files if (root / name).is_file()]
        if not existing:
            return False, "no_existing_file_to_edit"
        return True, "edit_existing_intent_with_existing_files"

    def run(self, task: TaskContext, callbacks: ExecutionCallbacks) -> AgentRunResult:
        steps: List[AgentStepTrace] = []
        targets = [n for n in requested_workspace_files(task.current_request)]
        if not targets:
            targets = ["README.md"]
        contents: Dict[str, str] = {}
        for name in targets:
            text = self._read_file(task, callbacks, name)
            contents[name] = text
            steps.append(AgentStepTrace(
                step_index=len(steps) + 1, thought=f"读取已有文件 {name}",
                tool_name="read_file", tool_args={"path": name},
                observation=text[:1200], ok=True, duration_ms=0.0,
            ))
        context = "\n\n".join(f"【{name}】\n{text[:2600]}" for name, text in contents.items())
        prompt = (
            "根据用户请求修改已有文件，只输出修改后的完整文件内容，不要解释或 Markdown 围栏。"
            "保留原有结构和无关内容，不要删除文件。\n"
            f"用户请求：{task.current_request[:1200]}\n\n现有内容：\n{context[:3200]}"
        )
        try:
            raw = str(callbacks.plain_answer(prompt, min(1800, task.max_output_tokens or 1800)) or "").strip()
        except Exception as exc:  # noqa: BLE001
            return AgentRunResult(final_answer=f"修改失败：{exc}", steps=steps, stopped_reason="incomplete")
        fence = re.search(r"```(?:[A-Za-z]+)?\s*([\s\S]*?)```", raw)
        new_content = (fence.group(1) if fence else raw).strip() + "\n"
        target = targets[0]
        call = callbacks.execute_tool("write_file", {"path": target, "content": new_content})
        ok = bool(isinstance(call, dict) and call.get("ok"))
        steps.append(AgentStepTrace(
            step_index=len(steps) + 1, thought=f"修改 {target}",
            tool_name="write_file", tool_args={"path": target},
            observation=str(call.get("result") or call.get("error") or "")[:1200] if isinstance(call, dict) else "",
            ok=ok, duration_ms=0.0,
        ))
        if not ok:
            return AgentRunResult(final_answer="文件修改失败", steps=steps, stopped_reason="incomplete")
        return AgentRunResult(
            final_answer=f"已修改 {target}，等待契约验收。",
            steps=steps, stopped_reason="completed",
        )


class DataSummaryRecipe(TaskRecipe):
    """读 CSV/JSON 数据 -> 脚本分析 -> 报告/产物。"""

    name = "data_summary"
    label = "数据汇总配方"
    steps = (
        RecipeStep("inspect", "diff", inputs=(), outputs=(), checks=()),
        RecipeStep("analyze", "python", inputs=(), outputs=(), checks=("stdout_contains_ref", "stdout_number_equals")),
        RecipeStep("report", "markdown", inputs=(), outputs=(), checks=("markdown_section",)),
    )

    @classmethod
    def supports(cls, task: TaskContext, contract: DeliveryContract) -> Tuple[bool, str]:
        request = task.current_request or ""
        if not re.search(r"csv|统计|汇总|分析|summary|aggregate", request, re.IGNORECASE):
            return False, "no_data_summary_intent"
        kinds = {a["kind"] for a in contract.artifacts}
        if "csv" not in kinds and "json" not in kinds:
            return False, "no_data_artifact"
        if "python" not in kinds:
            return False, "no_analysis_script"
        return True, "data_summary_intent"

    def run(self, task: TaskContext, callbacks: ExecutionCallbacks) -> AgentRunResult:
        steps: List[AgentStepTrace] = []
        files = requested_workspace_files(task.current_request)
        data_files = [n for n in files if n.lower().endswith((".csv", ".json"))]
        script = next((n for n in files if n.lower().endswith(".py")), "")
        report = next((n for n in files if n.lower().endswith((".md", ".txt"))), "")
        if not data_files or not script:
            return AgentRunResult(final_answer="缺少数据文件或分析脚本名", steps=steps, stopped_reason="incomplete")
        data_context = "\n\n".join(f"【{n}】\n{self._read_file(task, callbacks, n)[:2000]}" for n in data_files)
        prompt = (
            "只输出一个可直接运行的 Python 标准库脚本（不要解释或围栏），"
            f"读取 {data_files[0]} 并打印汇总结果与行数（格式：总数：N），"
            + (f"同时把同样内容写入 {report}（含 '# 运行结果' 标题）。" if report else "")
            + f"\n用户请求：{task.current_request[:1000]}\n数据预览：\n{data_context[:1600]}"
        )
        try:
            code = self._extract_content(str(callbacks.plain_answer(prompt, min(1800, task.max_output_tokens or 1800)) or ""), ".py")
        except Exception:
            code = ""
        if not code:
            return AgentRunResult(final_answer="未生成分析脚本", steps=steps, stopped_reason="incomplete")
        call = callbacks.execute_tool("write_file", {"path": script, "content": code})
        ok = bool(isinstance(call, dict) and call.get("ok"))
        steps.append(AgentStepTrace(1, "写入分析脚本", "write_file", {"path": script}, str(call)[:1000], ok, 0.0))
        if not ok:
            return AgentRunResult(final_answer="分析脚本写入失败", steps=steps, stopped_reason="incomplete")
        run = callbacks.execute_tool("run_python_file", {"path": script})
        run_ok = bool(isinstance(run, dict) and run.get("ok"))
        steps.append(AgentStepTrace(
            2, "运行分析脚本", "run_python_file", {"path": script},
            str(run.get("result") or run.get("error") or "")[:2000] if isinstance(run, dict) else "",
            run_ok, 0.0,
        ))
        if not run_ok:
            return AgentRunResult(final_answer="分析脚本运行失败", steps=steps, stopped_reason="incomplete")
        return AgentRunResult(final_answer="数据分析脚本已运行，等待契约验收。", steps=steps, stopped_reason="completed")


class RecipeRegistry:
    def __init__(self) -> None:
        self._recipes: List[Type[ExecutionStrategy]] = []

    def register(self, recipe: Type[ExecutionStrategy]) -> None:
        if not hasattr(recipe, "supports"):
            raise ValueError(f"recipe 必须声明 supports(): {recipe}")
        if recipe not in self._recipes:
            self._recipes.append(recipe)

    def select(
        self, task: TaskContext, contract: DeliveryContract
    ) -> Tuple[Optional[TaskRecipe], str]:
        for recipe_cls in self._recipes:
            supported, reason = recipe_cls.supports(task, contract)
            if supported:
                return recipe_cls(), reason
        return None, "no_supported_recipe"


RECIPES = RecipeRegistry()
