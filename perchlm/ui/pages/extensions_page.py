"""扩展中心页面：知识库/RAG、插件、MCP、手动更新检查与平台信息。"""

from __future__ import annotations

import datetime as dt
import html
import json
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from PySide6.QtCore import QSize, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from extensions.common import ErrorCode
from extensions.mcp.client import ToolRiskLevel
from perchlm.core.config import AppConfig, DEFAULT_APP_HOME, resource_root
from perchlm.core.conversation_state import RequestScope, build_request_scope, extract_turn_constraints
from perchlm.core.diagnostics import RunRecorder, compute_metrics, format_metrics_summary
from perchlm.core.extension_center import ExtensionCenter, McpServerRecord
from perchlm.core.inference import looks_like_vision_model
from perchlm.core.local_team import (
    SIMPLE_ROLE_PRESETS,
    LocalSubagentServer,
    make_simple_subagent,
    make_web_search_handler,
    run_agent_presearch,
)
from perchlm.core.model_capabilities import check_endpoint_health, detect_model_capabilities, resolve_agent_budget
from perchlm.core.agent_execution import (
    ExecutionCallbacks,
    ModelProfile,
    RunOrchestrator,
    TaskContext,
)
from perchlm.core.subagents import SubagentConfig, SubagentStore
from perchlm.core.response_contract import (
    LongformWorkflow,
    extract_deliverable_text,
    infer_deliverable_kind,
    is_longform_request,
    looks_like_invalid_final,
    should_use_longform,
    visible_char_count,
)
from perchlm.core.tool_agent import build_agent_loop, execute_agent_tool, extract_json_object
from perchlm.core.workspace_acceptance import snapshot_workspace_files
from perchlm.ui.layout_utils import fit_dialog, make_scrollable


class _KBImportWorker(QThread):
    progress = Signal(str)
    done = Signal(object, object)

    def __init__(self, center: ExtensionCenter, files: List[str]) -> None:
        super().__init__()
        self.center = center
        self.files = files

    def run(self) -> None:
        indexed: List[Tuple[str, Dict[str, object]]] = []
        errors: List[str] = []
        for raw in self.files:
            path = Path(raw)
            self.progress.emit(f"正在导入 {path.name} ...")
            try:
                result = self.center.import_kb_file(path)
                indexed.append((str(path), result))
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{path.name}：{exc}")
        self.done.emit(indexed, errors)


class _AddMcpServerDialog(QDialog):
    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("添加 MCP Server")
        fit_dialog(self, 620, 430)
        self.record: Optional[McpServerRecord] = None
        form = QFormLayout(self)

        self.server_id_in = QLineEdit()
        self.server_id_in.setPlaceholderText("例如 local_kb（字母/数字/下划线/短横线）")
        self.name_in = QLineEdit()
        self.transport_cb = QComboBox()
        self.transport_cb.addItems(["stdio", "http"])
        self.command_in = QLineEdit()
        self.command_in.setPlaceholderText('["python", "C:/path/to/mcp_server.py"]')
        self.url_in = QLineEdit()
        self.url_in.setPlaceholderText("http://127.0.0.1:8000/mcp")
        self.env_in = QLineEdit("{}")
        self.env_in.setPlaceholderText('{"API_KEY": "..."}')
        self.timeout_sb = QDoubleSpinBox()
        self.timeout_sb.setRange(1.0, 180.0)
        self.timeout_sb.setValue(15.0)
        self.timeout_sb.setSuffix(" 秒")

        form.addRow("Server ID：", self.server_id_in)
        form.addRow("显示名称：", self.name_in)
        form.addRow("传输方式：", self.transport_cb)
        form.addRow("启动命令（JSON 数组）：", self.command_in)
        form.addRow("HTTP 地址：", self.url_in)
        form.addRow("环境变量（JSON 对象，可选）：", self.env_in)
        form.addRow("调用超时：", self.timeout_sb)

        tip = QLabel(
            "stdio 模式会按你填写的命令启动本地子进程；HTTP 模式使用 JSON-RPC 2.0 POST。"
            "标准 MCP 工具未声明只读注解时默认按高风险处理，调用前会弹窗确认。"
        )
        tip.setWordWrap(True)
        tip.setObjectName("Faint")
        form.addRow(tip)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        form.addRow(btns)
        self.transport_cb.currentTextChanged.connect(self._on_transport_changed)
        self._on_transport_changed("stdio")

    def _on_transport_changed(self, text: str) -> None:
        is_stdio = text == "stdio"
        self.command_in.setEnabled(is_stdio)
        self.url_in.setEnabled(not is_stdio)

    def _build_record(self) -> McpServerRecord:
        server_id = self.server_id_in.text().strip()
        if not re.fullmatch(r"[A-Za-z0-9_\-]{1,64}", server_id):
            raise ValueError("Server ID 只能包含字母、数字、下划线和短横线")
        transport = self.transport_cb.currentText()
        command: List[str] = []
        url = ""
        if transport == "stdio":
            raw_cmd = self.command_in.text().strip()
            if not raw_cmd:
                raise ValueError("stdio 模式必须填写启动命令 JSON 数组")
            try:
                parsed = json.loads(raw_cmd)
            except Exception as exc:  # noqa: BLE001
                raise ValueError(f"启动命令不是合法 JSON：{exc}") from exc
            if not isinstance(parsed, list) or not parsed or not all(isinstance(x, str) for x in parsed):
                raise ValueError("启动命令必须是字符串数组，例如 [\"python\", \"server.py\"]")
            command = [str(x) for x in parsed]
        else:
            url = self.url_in.text().strip()
            if not url.lower().startswith(("http://", "https://")):
                raise ValueError("HTTP 模式地址必须以 http:// 或 https:// 开头")
        raw_env = self.env_in.text().strip() or "{}"
        try:
            env_obj = json.loads(raw_env)
        except Exception as exc:  # noqa: BLE001
            raise ValueError(f"环境变量不是合法 JSON：{exc}") from exc
        if not isinstance(env_obj, dict):
            raise ValueError("环境变量必须是 JSON 对象")
        env = {str(k): str(v) for k, v in env_obj.items()}
        return McpServerRecord(
            server_id=server_id,
            name=self.name_in.text().strip() or server_id,
            transport=transport,
            command=command,
            url=url,
            env=env,
            timeout_sec=float(self.timeout_sb.value()),
        )

    def accept(self) -> None:
        try:
            self.record = self._build_record()
        except ValueError as exc:
            QMessageBox.warning(self, "配置错误", str(exc))
            return
        super().accept()


class _SubagentDialog(QDialog):
    def __init__(self, agent: Optional[SubagentConfig] = None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        from perchlm.ui.theme import T

        self.setWindowTitle("编辑子智能体" if agent else "添加子智能体")
        fit_dialog(self, 620, 600)
        self.agent: Optional[SubagentConfig] = None
        form = QFormLayout(self)

        self.id_in = QLineEdit(agent.id if agent else "")
        self.id_in.setPlaceholderText("例如 researcher；小写字母开头，最长 32 位")
        self.id_in.setReadOnly(agent is not None)
        self.name_in = QLineEdit(agent.name if agent else "")
        self.enabled_cb = QCheckBox("允许主智能体委派给此子智能体")
        self.enabled_cb.setChecked(agent.enabled if agent else False)
        self.system_prompt_in = QPlainTextEdit(agent.system_prompt if agent else "")
        self.system_prompt_in.setPlaceholderText("描述子智能体的职责、输出要求和事实约束")
        self.system_prompt_in.setMaximumHeight(120)
        self.max_steps_sb = QSpinBox()
        self.max_steps_sb.setRange(1, 12)
        self.max_steps_sb.setValue(agent.max_steps if agent else 3)
        self.max_steps_sb.setSuffix(" 步")
        self.timeout_sb = QSpinBox()
        self.timeout_sb.setRange(5, 600)
        self.timeout_sb.setValue(agent.timeout_seconds if agent else 90)
        self.timeout_sb.setSuffix(" 秒")
        self.endpoint_in = QLineEdit(agent.endpoint_url if agent else "")
        self.endpoint_in.setPlaceholderText("留空复用主智能体；例如 http://127.0.0.1:11436/v1")
        self.api_key_in = QLineEdit(agent.api_key if agent else "")
        self.api_key_in.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key_in.setPlaceholderText("留空复用主智能体 API Key")
        self.model_in = QLineEdit(agent.model if agent else "")
        self.model_in.setPlaceholderText("独立接口需要指定模型名时填写；默认 local")
        self.tools_in = QLineEdit(", ".join(agent.tools) if agent else "")
        self.tools_in.setPlaceholderText("工具白名单，逗号分隔；留空继承主智能体工具（不含委派）")

        form.addRow("ID：", self.id_in)
        form.addRow("显示名称：", self.name_in)
        form.addRow("启用状态：", self.enabled_cb)
        form.addRow("系统提示词：", self.system_prompt_in)
        form.addRow("最多步数：", self.max_steps_sb)
        form.addRow("总时限：", self.timeout_sb)
        form.addRow("独立 OpenAI 兼容接口：", self.endpoint_in)
        form.addRow("独立接口 API Key：", self.api_key_in)
        form.addRow("模型名：", self.model_in)
        form.addRow("工具白名单：", self.tools_in)
        tip = QLabel(
            "本期仅支持串行委派，不会自动启动第二个 llama-server。独立接口必须已经运行；"
            "子智能体不能再次委派，写操作/命令执行类 MCP 工具不会进入其自动工具集。"
        )
        tip.setWordWrap(True)
        tip.setObjectName("WarnText")
        tip.setStyleSheet(f"color:{T.warn};")
        form.addRow(tip)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def accept(self) -> None:
        try:
            tools = [part.strip() for part in re.split(r"[,，\n]", self.tools_in.text()) if part.strip()]
            self.agent = SubagentConfig.from_dict({
                "id": self.id_in.text(),
                "name": self.name_in.text(),
                "enabled": self.enabled_cb.isChecked(),
                "system_prompt": self.system_prompt_in.toPlainText(),
                "max_steps": self.max_steps_sb.value(),
                "timeout_seconds": self.timeout_sb.value(),
                "endpoint_url": self.endpoint_in.text(),
                "api_key": self.api_key_in.text(),
                "model": self.model_in.text(),
                "tools": tools,
            })
        except ValueError as exc:
            QMessageBox.warning(self, "配置错误", str(exc))
            return
        super().accept()


def _fallback_agent_result(plain_answer: str, steps: object = None):
    """工具循环失败后的降级直答：必须标 fallback，不能伪装成 completed。"""
    from extensions.agent.loop import AgentRunResult

    return AgentRunResult(
        final_answer=str(plain_answer or ""),
        steps=list(steps or []),  # type: ignore[arg-type]
        stopped_reason="fallback",
    )


class _AgentWorker(QThread):
    step_sig = Signal(object)
    subagent_sig = Signal(object)
    tools_sig = Signal(object)
    search_sig = Signal(object)
    done_sig = Signal(object)
    error_sig = Signal(str)

    def __init__(
        self,
        center: ExtensionCenter,
        endpoint_url: str,
        api_key: str,
        goal: str,
        max_steps: int,
        *,
        app_config: Optional[AppConfig] = None,
        simple_subagent_model: str = "",
        simple_role: str = "researcher",
        web_search_enabled: bool = False,
        workspace_dir: str = "",
        search_query: str = "",
        current_request: str = "",
        request_scope: Optional[RequestScope] = None,
        prompt_char_budget: int = 0,
        max_output_tokens: int = 0,
        model_path: str = "",
        execution_mode: str = "",
        run_dir: str = "",
        presearch_override: Optional[Dict[str, Any]] = None,
        app_home: Optional[Path] = None,
        sampling: Optional[Dict[str, Any]] = None,
        contract_override: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__()
        self.center = center
        self.endpoint_url = endpoint_url
        self.api_key = api_key
        self.goal = goal
        self.max_steps = max_steps
        self.app_config = app_config
        self.simple_subagent_model = simple_subagent_model.strip()
        self.simple_role = simple_role or "researcher"
        self.web_search_enabled = bool(web_search_enabled)
        self.workspace_dir = str(workspace_dir or "").strip()
        self.search_query = str(search_query or "").strip()
        self.current_request = str(current_request or "").strip() or self.search_query or self.goal
        self.request_scope = request_scope
        self.prompt_char_budget = int(prompt_char_budget or 0)
        self.max_output_tokens = int(max_output_tokens or 0)
        self.model_path = str(model_path or "").strip()
        self.execution_mode = str(
            execution_mode or getattr(self.app_config, "agent_execution_mode", "auto") or "auto"
        )
        self.run_dir = str(run_dir or "").strip()
        self.presearch_override = presearch_override
        self.app_home = app_home
        self.sampling = dict(sampling or {"temperature": 0.3, "top_p": 0.9, "seed": 42})
        self.contract_override = contract_override
        self.active_strategy = ""
        self.active_orchestrator = None
        self.loop = None
        self.tools = []
        self.local_server: Optional[LocalSubagentServer] = None
        self._cancel_event = threading.Event()
        self.recorder = RunRecorder()

    def run(self) -> None:
        server: Optional[LocalSubagentServer] = None
        started_at = time.monotonic()
        scope_snapshot = self.request_scope
        try:
            self.recorder.record(
                "start",
                request_chars=len(self.current_request or ""),
                web_search_enabled=self.web_search_enabled,
                workspace_mode=bool(self.workspace_dir),
                has_subagent=bool(self.simple_subagent_model),
                used_history=bool(scope_snapshot.history_allowed) if scope_snapshot is not None else False,
                history_refs=len(scope_snapshot.history_refs) if scope_snapshot is not None else 0,
                long_term_memories=len(scope_snapshot.long_term_memories) if scope_snapshot is not None else 0,
                topic=(scope_snapshot.topic if scope_snapshot is not None else ""),
                min_chars=(scope_snapshot.min_chars if scope_snapshot is not None else 0),
            )
        except Exception:
            pass
        try:
            goal_for_loop = self.goal
            web_handler = None
            pre = dict(self.presearch_override or {})
            if pre.get("context") and not self.web_search_enabled:
                goal_for_loop = self.goal + "\n\n" + str(pre["context"])
            if self.web_search_enabled and self.app_config is not None:
                base_web_handler = make_web_search_handler(self.app_config)
                web_handler = base_web_handler
                pre = run_agent_presearch(self.search_query or self.goal, self.app_config)
                self.search_sig.emit(pre)
                if pre.get("context"):
                    goal_for_loop = self.goal + "\n\n" + str(pre["context"])
                if pre.get("results"):
                    # 主模型看到预搜索上下文后经常会再调一次同样的 web_search；
                    # 第二次的完整搜索上下文会超过 4096 token，直接导致 HTTP 400。
                    def _norm_search(value: object) -> str:
                        return re.sub(r"[\s，,。.!！?？的]", "", str(value or ""))

                    pre_norm = _norm_search(pre.get("query") or "")

                    def _dedupe_web_handler(arguments: Dict[str, Any]) -> Dict[str, Any]:
                        query_norm = _norm_search(arguments.get("query") or "")
                        if pre_norm and query_norm and (
                            pre_norm in query_norm or query_norm in pre_norm
                        ):
                            return {
                                "ok": True,
                                "result": (
                                    "本轮已经在用户消息里预先联网搜索并给出资料，"
                                    "请直接使用这些来源回答，不要重复调用 web_search。"
                                    "如需补充搜索，请换更具体的关键词。"
                                ),
                            }
                        return base_web_handler(arguments)

                    web_handler = _dedupe_web_handler
            agents_override = None
            if self.simple_subagent_model:
                if self.app_config is None:
                    raise RuntimeError("未提供应用配置，不能启动子模型。")
                server = LocalSubagentServer(self.app_config, self.simple_subagent_model)
                self.local_server = server
                ok, error = server.start(cancel_event=self._cancel_event)
                if not ok:
                    try:
                        self.recorder.record(
                            "finish",
                            stopped_reason="subagent_start_failed",
                            error=error or "子模型启动失败",
                            elapsed_ms=round((time.monotonic() - started_at) * 1000, 1),
                        )
                    except Exception:
                        pass
                    self.error_sig.emit(error or "子模型启动失败")
                    return
                agents_override = [
                    make_simple_subagent(
                        self.simple_role,
                        server.endpoint_url,
                        server.api_key,
                        include_web_search=self.web_search_enabled,
                        search_context=str(pre.get("context") or ""),
                    )
                ]
            extra_tools = None
            if self.workspace_dir:
                from perchlm.core.workspace_tools import build_workspace_tools

                extra_tools = build_workspace_tools(
                    self.workspace_dir,
                    python_scan=bool(getattr(self.app_config, "workspace_python_scan", True)),
                )
            # 请求前端点健康检查（P1-1）：连接拒绝 / 401 / 503 给出可读错误，不盲目进入工具循环。
            health_ok, health_msg = check_endpoint_health(
                self.endpoint_url, api_key=self.api_key, timeout=2.0
            )
            if not health_ok:
                try:
                    self.recorder.record("error", error=health_msg, elapsed_ms=round((time.monotonic() - started_at) * 1000, 1))
                except Exception:
                    pass
                self.error_sig.emit(health_msg)
                return
            self.loop, self.tools = build_agent_loop(
                self.center,
                self.endpoint_url,
                self.api_key,
                max_steps=self.max_steps,
                subagent_event_callback=self.subagent_sig.emit,
                subagent_agents=agents_override,
                web_search_handler=web_handler,
                extra_tools=extra_tools,
                max_observation_chars=2000 if self.workspace_dir else 1500,
                prompt_char_budget=self.prompt_char_budget,
                max_output_tokens=self.max_output_tokens,
            )
            self.tools_sig.emit([tool.name for tool in self.tools])
            if self._cancel_event.is_set():
                self.loop.abort()
            workspace_before = (
                snapshot_workspace_files(self.workspace_dir) if self.workspace_dir else {}
            )
            result = self._execute_with_orchestrator(
                goal_for_loop, pre, agents_override, workspace_before
            )
            try:
                self.recorder.record(
                    "finish",
                    stopped_reason=str(getattr(result, "stopped_reason", "") or ""),
                    execution_strategy=str(getattr(result, "execution_strategy", "") or ""),
                    route_reason=str(getattr(result, "route_reason", "") or ""),
                    final_chars=len(str(getattr(result, "final_answer", "") or "")),
                    delegations=int(getattr(getattr(self.loop, "subagent_manager", None), "delegation_count", 0) or 0),
                    elapsed_ms=round((time.monotonic() - started_at) * 1000, 1),
                )
            except Exception:
                pass
            self.done_sig.emit(result)
        except Exception as exc:  # noqa: BLE001
            try:
                self.recorder.record(
                    "error",
                    error=str(exc),
                    elapsed_ms=round((time.monotonic() - started_at) * 1000, 1),
                )
            except Exception:
                pass
            self.error_sig.emit(str(exc))
        finally:
            if server is not None:
                server.stop()
            self.local_server = None

    def abort(self) -> None:
        self._cancel_event.set()
        if self.loop is not None:
            self.loop.abort()

    def _execute_with_orchestrator(
        self,
        goal_for_loop: str,
        pre: Dict[str, Any],
        agents_override: object,
        workspace_before: Dict[str, Any],
    ):
        """把 Qt worker 适配成核心执行策略，策略和验收不依赖界面。"""
        try:
            caps = detect_model_capabilities(self.model_path) if self.model_path else None
        except Exception:
            caps = None
        profile = ModelProfile.from_capabilities(caps, self.model_path)

        def _run_loop(prompt: str):
            # 关键：AgentLoop 内部持有正式工作区工具集；在 Orchestrator 生命周期内
            # 临时把 tool_executor 切换到 staging 回调，确保所有自由策略写入都进
            # 暂存区与 ArtifactLedger，杜绝绕过契约提交直接改正式工作区。
            old_executor = getattr(self.loop, "tool_executor", None)
            orch = getattr(self, "active_orchestrator", None)
            active_cb = getattr(orch, "active_callbacks", None)
            try:
                if active_cb is not None and callable(getattr(active_cb, "execute_tool", None)):
                    self.loop.tool_executor = lambda name, args: active_cb.execute_tool(name, args)
                return self.loop.run(prompt, on_step=self.step_sig.emit)
            finally:
                self.loop.tool_executor = old_executor

        def _delegate(role: str, subtask: str):
            return self.loop.subagent_manager.delegate({"agent_id": role, "task": subtask})

        def _delegate_review(role: str, subtask: str):
            # 引导式复核直接普通对话调用，避免 1.5B 被工具/JSON 协议诱导出占位文本。
            return self.loop.subagent_manager.delegate_plain_review(role, subtask)

        def _delegation_count() -> int:
            try:
                return int(self.loop.subagent_manager.delegation_count or 0)
            except Exception:
                return 0

        task = TaskContext(
            goal=self.goal,
            goal_for_loop=goal_for_loop,
            current_request=self.current_request,
            workspace_dir=self.workspace_dir,
            search_query=self.search_query,
            presearch=pre,
            workspace_before=workspace_before,
            has_simple_agent=bool(agents_override),
            simple_role=self.simple_role,
            longform=should_use_longform(self.current_request, workspace_dir=self.workspace_dir),
            execution_mode=self.execution_mode,
            model_profile=profile,
            max_output_tokens=self.max_output_tokens or 1024,
            cancel_event=self._cancel_event,
            contract_override=self.contract_override,
            source_ids=list((self.presearch_override or {}).get("source_ids") or []),
        )
        callbacks = ExecutionCallbacks(
            run_loop=_run_loop,
            run_longform=lambda: self._run_longform_workflow(pre, bool(agents_override)),
            plain_answer=lambda prompt, tokens: self._plain_model_answer(
                prompt, max_tokens=tokens, extract=False
            ),
            execute_tool=lambda name, args: execute_agent_tool(self.tools, name, args),
            delegate=_delegate,
            delegate_review=_delegate_review,
            delegation_count=_delegation_count,
            emit_step=self.step_sig.emit,
            emit_notice=lambda text: self.subagent_sig.emit({"type": "notice", "text": text}),
        )
        orch = RunOrchestrator(
            task, callbacks,
            app_home=self.app_home or DEFAULT_APP_HOME,
            run_dir=self.run_dir or None,
            source_ids=list(pre.get("source_ids") or []),
        )
        self.active_orchestrator = orch
        try:
            result = orch.run()
            try:
                # 交付文件卡的数据通路：验收通过并已提交的产物，把正式工作区路径带回 UI。
                # 只读运行清单（commit_report），不改验收/提交逻辑。
                manifest = getattr(orch, "manifest", None) or {}
                commit = manifest.get("commit") or {}
                committed = list(commit.get("committed") or [])
                workspace = str(manifest.get("workspace_dir") or self.workspace_dir or "")
                if (
                    committed
                    and workspace
                    and str(getattr(result, "stopped_reason", "")) == "completed"
                ):
                    result.committed_files = [str(Path(workspace) / name) for name in committed]
            except Exception:
                pass
        finally:
            self.active_orchestrator = None
        self.active_strategy = str(getattr(result, "execution_strategy", "") or "")
        return result

    def _staging_workspace_dir(self) -> str:
        orch = getattr(self, "active_orchestrator", None)
        staging_dir = str(getattr(orch, "active_workspace_dir", "") or "")
        return staging_dir or self.workspace_dir

    def _run_longform_workflow(self, pre: Dict[str, Any], has_simple_agent: bool):
        """Qt 适配层：长文阶段机编排已搬到 perchlm.core.longform_runner。"""
        from perchlm.core.longform_runner import LongformCallbacks, run_longform_workflow

        workspace = self._staging_workspace_dir()
        orch = getattr(self, "active_orchestrator", None)
        session = getattr(orch, "staging", None)

        def _save(content: str, scope: RequestScope) -> Path:
            path = self._save_longform_to_workspace(content, scope, workspace_dir=workspace)
            if session is not None and callable(getattr(session.ledger, "record", None)):
                session.ledger.record(path, writer_step="longform_workflow")
            return path

        return run_longform_workflow(LongformCallbacks(
            current_request=self.current_request,
            presearch=pre,
            scope=self.request_scope,
            has_simple_agent=has_simple_agent,
            simple_role=self.simple_role,
            workspace_dir=workspace,
            cancel_event=self._cancel_event,
            plain_answer=self._plain_model_answer,
            delegate=lambda args: self.loop.subagent_manager.delegate(args),
            emit_notice=self.subagent_sig.emit,
            save_to_workspace=_save,
            looks_like_bad_final=self._looks_like_bad_final,
        ))

    def _save_longform_to_workspace(
        self, content: str, scope: RequestScope, *, workspace_dir: str = ""
    ) -> Path:
        """项目模式：把阶段机产出的正文生成到工作区（不覆盖旧文件，生成后重新打开验收）。"""
        from perchlm.core.document_files import generate_document

        workspace = Path(workspace_dir or self.workspace_dir).expanduser()
        workspace.mkdir(parents=True, exist_ok=True)
        kind = infer_deliverable_kind(
            self.current_request,
            file_format=str(getattr(scope, "file_format", "") or ""),
        )
        return generate_document(
            content,
            kind,
            output_dir=workspace,
            expected_topic=scope.topic,
            forbidden_topics=scope.forbidden_topics,
            min_chars=int(scope.min_chars or 0),
        )

    @staticmethod
    def _requested_min_chars(text: str) -> int:
        match = re.search(
            r"(?:不少于|至少|不低于)\s*(\d+)\s*字|(\d+)\s*字以上",
            text or "",
        )
        if not match:
            return 0
        try:
            return int(match.group(1) or match.group(2) or 0)
        except Exception:
            return 0

    @staticmethod
    def _looks_like_bad_final(text: str) -> bool:
        value = (text or "").strip()
        if not value:
            return True
        if value.startswith(("长文工作流未通过验收", "文件生成前验收失败", "生成文件验收失败")):
            return True
        return looks_like_invalid_final(value)

    @staticmethod
    def _extract_text_from_model_json(text: str) -> str:
        """模型偶尔会回 JSON/tool_call；只取其中可交付的正文，不把 thought 当文章。"""
        return extract_deliverable_text((text or "").strip())

    def _plain_model_answer(
        self,
        prompt: str,
        timeout: float = 120.0,
        *,
        max_tokens: int = 768,
        extract: bool = True,
    ) -> str:
        """无工具直线调用主模型；extract=False 时保留 JSON/代码等原始输出。"""
        from urllib.request import Request, urlopen

        url = self.endpoint_url.strip().rstrip("/")
        if not url.endswith("/chat/completions"):
            url += "/chat/completions"
        payload = {
            "model": "local",
            "stream": False,
            "temperature": float(self.sampling.get("temperature", 0.3)),
            "top_p": float(self.sampling.get("top_p", 0.9)),
            "seed": int(self.sampling.get("seed", 42)),
            "max_tokens": int(max_tokens),
            "messages": [{"role": "user", "content": prompt}],
        }
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        req = Request(
            url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        content = str(data["choices"][0]["message"].get("content") or "").strip()
        return self._extract_text_from_model_json(content) if extract else content


class ExtensionsPage(QWidget):
    """扩展中心：所有扩展模块的可见管理入口。

    UI 骨架统一用 UI Kit（`theme.T` + `components` + `kit_ui`）；业务方法（插件启停、MCP 增删、
    知识库重建、更新检查、智能体运行）保持原样，只把控件换成 Kit 组件并接回原回调。
    """

    def __init__(
        self,
        center: ExtensionCenter,
        parent: Optional[QWidget] = None,
        *,
        model_endpoint_provider: Optional[Callable[[], Tuple[str, str]]] = None,
        app_config: Optional[AppConfig] = None,
        local_model_list_provider: Optional[Callable[[], List[Tuple[str, str]]]] = None,
        active_model_path_provider: Optional[Callable[[], str]] = None,
    ) -> None:
        super().__init__(parent)
        self.center = center
        self.model_endpoint_provider = model_endpoint_provider
        self.app_config = app_config
        self.local_model_list_provider = local_model_list_provider
        self.active_model_path_provider = active_model_path_provider
        self._simple_choices_initialized = False
        self._last_agent_answer = ""
        self._last_agent_goal = ""
        self._last_agent_search_query = ""
        self._last_agent_search_results: list = []
        self._kb_worker: Optional[_KBImportWorker] = None
        self._agent_worker: Optional[_AgentWorker] = None
        self._update_manifest = None
        self._update_updater = None
        self.subagent_store = SubagentStore()
        self._subagents: List[SubagentConfig] = []
        self._init_ui()
        self._refresh_subagents()
        self._refresh_simple_subagent_choices()
        self._refresh_kb()
        self._refresh_plugins()
        self._refresh_mcp()
        self._refresh_platform()
        self._load_updater_settings()

    # ================================================================== UI
    def _init_ui(self) -> None:
        from perchlm.ui import kit_ui as components

        root = QVBoxLayout(self)
        root.setContentsMargins(*components.page_margins())
        root.setSpacing(14)
        root.addWidget(components.PageHeader(
            "扩展中心",
            "知识库、插件、MCP 与子智能体；插件按可信代码在主进程内运行。",
        ))
        self.tabs = QTabWidget()
        # Kit qss 没覆盖 QTabWidget / QListWidget / QTextBrowser，这里只补这三类控件，
        # 颜色全部取 theme token，不新增视觉数值。
        self.setStyleSheet(self._page_qss())
        self._plugin_rows: Dict[str, QWidget] = {}
        # 每个 Tab 内容包一层滚动区：小窗口时各页可滚到底，不裁切。
        self.tabs.addTab(make_scrollable(self._build_kb_tab()), "知识库 / RAG")
        self.tabs.addTab(make_scrollable(self._build_plugins_tab()), "插件")
        self.tabs.addTab(make_scrollable(self._build_mcp_tab()), "MCP")
        self.tabs.addTab(make_scrollable(self._build_agent_tab()), "双模型协作（实验）")
        self.tabs.addTab(make_scrollable(self._build_system_tab()), "更新与平台")
        root.addWidget(self.tabs)

    # ------------------------------------------------------------ Kit 骨架零件
    def _page_qss(self) -> str:
        """补 Kit qss 缺的控件样式：页签（Segmented 观感）、列表、富文本输出框。"""
        from perchlm.ui.theme import T

        return f"""
QTabWidget::pane {{ border:none; background:transparent; }}
QTabBar {{ background:transparent; }}
QTabBar::tab {{ background:transparent; color:{T.text2}; border:1px solid transparent;
  border-radius:{T.radius_sm}px; padding:5px 14px; margin:0 4px 8px 0; min-height:28px; }}
QTabBar::tab:hover {{ color:{T.text}; background:{T.raised}; }}
QTabBar::tab:selected {{ background:{T.raised2}; color:{T.text}; }}
QListWidget {{ background:{T.inset}; border:1px solid {T.border_soft}; border-radius:{T.radius_sm}px;
  padding:6px; color:{T.text2}; outline:none; }}
QListWidget::item {{ border-radius:{T.radius_sm}px; padding:3px 6px; }}
QListWidget::item:hover {{ background:{T.raised}; color:{T.text}; }}
QListWidget::item:selected {{ background:{T.accent_soft}; color:{T.text}; }}
QListWidget#PluginList {{ background:transparent; border:none; padding:0px; }}
QListWidget#PluginList::item {{ background:transparent; border:none; padding:0px; }}
QListWidget#PluginList::item:hover, QListWidget#PluginList::item:selected {{ background:transparent; }}
QTextBrowser {{ background:{T.inset}; border:1px solid {T.border_soft};
  border-radius:{T.radius_sm}px; color:{T.text2}; }}
"""

    def _btn(self, text: str, slot, *, kind: str = "secondary", icon_name: str = "") -> QPushButton:
        """Kit 按钮：建好后立即接回原回调（只换壳，不改行为）。"""
        from perchlm.ui import kit_ui as components

        button = components.button(text, kind=kind, icon_name=icon_name)
        button.clicked.connect(slot)
        return button

    def _tab_shell(self) -> tuple:
        """每个 Tab 的公共骨架：透明底 + Kit 间距的内容列。"""
        tab = QWidget()
        col = QVBoxLayout(tab)
        col.setContentsMargins(0, 12, 0, 0)
        col.setSpacing(12)
        return tab, col

    def _row(self, spacing: int = 8) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(spacing)
        return row

    # ================================================================== KB tab
    def _build_kb_tab(self) -> QWidget:
        """知识库 / RAG：文档管理一张 Card，检索测试一张 Card。"""
        from perchlm.ui import kit_ui as components

        tab, col = self._tab_shell()

        doc_card = components.Card("知识库文档")
        self.kb_path_lbl = components.label("", kind="Faint", wrap=True)
        self.kb_status_lbl = components.label("", kind="AccentText", wrap=True)
        doc_card.add(self.kb_path_lbl)
        doc_card.add(self.kb_status_lbl)
        buttons = self._row()
        self.kb_import_btn = self._btn(
            "导入文档（txt / md / html / docx / pdf）", self._on_kb_import,
            kind="primary", icon_name="plus",
        )
        buttons.addWidget(self.kb_import_btn)
        buttons.addWidget(self._btn("删除选中文档", self._on_kb_delete, kind="ghost"))
        buttons.addWidget(self._btn("重建索引", self._on_kb_rebuild))
        buttons.addWidget(self._btn("刷新", self._refresh_kb, kind="ghost", icon_name="refresh"))
        buttons.addStretch(1)
        doc_card.add_layout(buttons)
        doc_card.add(components.label("已入库文档", kind="SectionTitle"))
        self.kb_list = QListWidget()
        self.kb_list.setMinimumHeight(140)
        doc_card.add(self.kb_list)
        col.addWidget(doc_card)

        search_card = components.Card(
            "检索测试",
            "当前内置未加载本地向量模型，默认使用 BM25 关键词检索。",
        )
        search_row = self._row()
        self.kb_search_in = QLineEdit()
        self.kb_search_in.setPlaceholderText("输入问题或关键词，测试本地知识库检索...")
        self.kb_search_in.returnPressed.connect(self._on_kb_search)
        search_row.addWidget(self.kb_search_in, stretch=1)
        search_row.addWidget(self._btn("检索测试", self._on_kb_search, kind="primary", icon_name="search"))
        search_card.add_layout(search_row)
        self.kb_results = QTextBrowser()
        self.kb_results.setOpenExternalLinks(False)
        self.kb_results.setPlaceholderText("检索结果会显示在这里。")
        search_card.body.addWidget(self.kb_results, 1)
        col.addWidget(search_card, 1)
        return tab

    # ================================================================== plugins tab
    def _build_plugins_tab(self) -> QWidget:
        """插件：来源说明、已安装插件（Kit PluginRow）、工具测试三张 Card。"""
        from perchlm.ui import kit_ui as components

        tab, col = self._tab_shell()

        source_card = components.Card("插件来源")
        # 安全提示保留原来的高亮语义，颜色换成 Kit 的 WarnText token。
        source_card.add(components.label(
            "插件以当前用户权限在 PerchLM 进程内执行 Python 代码；权限声明是宿主接口层面的约束，"
            "不是系统级沙箱。只安装你信任来源的插件。",
            kind="WarnText", wrap=True,
        ))
        self.plugin_path_lbl = components.label("", kind="Faint", wrap=True)
        source_card.add(self.plugin_path_lbl)
        row1 = self._row()
        self.plugin_dir_btn = self._btn("安装目录插件", self._on_plugin_install_dir)
        self.plugin_zip_btn = self._btn("安装 ZIP 插件", self._on_plugin_install_zip)
        self.plugin_example_btn = self._btn(
            "安装并启用示例计算器", self._on_plugin_install_example, kind="primary", icon_name="plus",
        )
        row1.addWidget(self.plugin_dir_btn)
        row1.addWidget(self.plugin_zip_btn)
        row1.addWidget(self.plugin_example_btn)
        row1.addWidget(self._btn("刷新", self._refresh_plugins, kind="ghost", icon_name="refresh"))
        row1.addStretch(1)
        source_card.add_layout(row1)
        col.addWidget(source_card)

        list_card = components.Card(
            "已安装插件",
            "每个插件是一张卡：右上角设置入口、开关直接启停；下方徽章显示权限、可信代码与状态。",
        )
        self.plugin_empty = components.EmptyState(
            "还没有安装插件",
            "点上面的「安装并启用示例计算器」就能看到插件卡片、权限徽章与启停开关。",
            icon_name="puzzle",
        )
        # 空状态里的说明是折行文字，给足高度，避免在窄窗口下被裁掉。
        self.plugin_empty.setMinimumHeight(170)
        list_card.add(self.plugin_empty)
        self.plugin_list = QListWidget()
        self.plugin_list.setObjectName("PluginList")
        self.plugin_list.setMinimumHeight(170)
        self.plugin_list.setSpacing(6)
        self.plugin_list.currentRowChanged.connect(self._mark_selected_plugin)
        list_card.add(self.plugin_list)
        row2 = self._row()
        row2.addWidget(self._btn("启用选中", self._on_plugin_enable))
        row2.addWidget(self._btn("禁用选中", self._on_plugin_disable))
        row2.addWidget(self._btn("卸载选中", self._on_plugin_uninstall, kind="ghost", icon_name="trash"))
        row2.addStretch(1)
        list_card.add_layout(row2)
        col.addWidget(list_card, 1)

        test_card = components.Card(
            "工具测试",
            "选择已启用插件的工具，填 JSON 参数后调用；结果只在本页显示，不进入对话。",
        )
        test_row = self._row()
        test_row.addWidget(components.label("工具", kind="Muted"))
        self.plugin_tool_cb = QComboBox()
        self.plugin_tool_cb.setMinimumContentsLength(10)
        self.plugin_tool_cb.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.plugin_tool_cb.currentIndexChanged.connect(self._on_plugin_tool_changed)
        self.plugin_args_in = QLineEdit('{"expression":"(12 + 8) * 3"}')
        self.plugin_args_in.setPlaceholderText("JSON 参数")
        test_row.addWidget(self.plugin_tool_cb)
        test_row.addWidget(self.plugin_args_in, stretch=1)
        test_row.addWidget(self._btn("调用工具", self._on_plugin_call_tool, icon_name="play"))
        test_card.add_layout(test_row)
        self.plugin_output = QPlainTextEdit()
        self.plugin_output.setReadOnly(True)
        self.plugin_output.setPlaceholderText("插件工具调用结果会显示在这里。")
        test_card.body.addWidget(self.plugin_output, 1)
        col.addWidget(test_card, 1)
        return tab

    # ================================================================== MCP tab
    def _build_mcp_tab(self) -> QWidget:
        """MCP：连接方式、已配置服务器、工具调用三张 Card。"""
        from perchlm.ui import kit_ui as components

        tab, col = self._tab_shell()

        head_card = components.Card(
            "连接方式",
            "stdio MCP 以本地子进程运行；工具默认按高风险处理，除非服务器明确标注只读。"
            "HTTP 传输是简化的 JSON-RPC 2.0 POST，不支持完整 MCP Streamable HTTP 会话/SSE/OAuth；"
            "第三方客户端兼容性待验证。",
        )
        self.mcp_path_lbl = components.label("", kind="Faint", wrap=True)
        head_card.add(self.mcp_path_lbl)
        head_card.add(components.label(
            "调用写操作/命令执行工具前会弹窗确认。", kind="WarnText", wrap=True,
        ))
        row1 = self._row()
        add_btn = self._btn("添加服务器", self._on_mcp_add, kind="primary", icon_name="plus")
        add_self_btn = self._btn("添加本机 MCP 服务", self._on_mcp_add_self)
        add_self_btn.setToolTip(
            "用同一个 PerchLM.exe 的 --mcp-server 模式登记本机 MCP 服务（源码运行时用 mcp_server.py）"
        )
        row1.addWidget(add_btn)
        row1.addWidget(add_self_btn)
        row1.addWidget(self._btn("删除配置", self._on_mcp_delete, kind="ghost", icon_name="trash"))
        row1.addWidget(self._btn("刷新", self._refresh_mcp, kind="ghost", icon_name="refresh"))
        row1.addStretch(1)
        head_card.add_layout(row1)
        row2 = self._row()
        row2.addWidget(self._btn("启动选中", self._on_mcp_start, icon_name="play"))
        row2.addWidget(self._btn("停止选中", self._on_mcp_stop, icon_name="stop"))
        row2.addWidget(self._btn("停止全部", self._on_mcp_stop_all, kind="ghost"))
        row2.addStretch(1)
        head_card.add_layout(row2)
        col.addWidget(head_card)

        list_card = components.Card("已配置 MCP Server")
        self.mcp_list = QListWidget()
        self.mcp_list.setMinimumHeight(120)
        list_card.add(self.mcp_list)
        self.mcp_status_lbl = components.label("", kind="AccentText", wrap=True)
        list_card.add(self.mcp_status_lbl)
        col.addWidget(list_card)

        call_card = components.Card("工具调用（高风险需手动确认）")
        call_row = self._row()
        call_row.addWidget(components.label("已启动 MCP 工具", kind="Muted"))
        self.mcp_tool_cb = QComboBox()
        self.mcp_tool_cb.setMinimumContentsLength(10)
        self.mcp_tool_cb.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.mcp_args_in = QLineEdit("{}")
        self.mcp_args_in.setPlaceholderText("JSON 参数")
        call_row.addWidget(self.mcp_tool_cb)
        call_row.addWidget(self.mcp_args_in, stretch=1)
        call_row.addWidget(self._btn("调用工具", self._on_mcp_call_tool, icon_name="play"))
        call_card.add_layout(call_row)
        self.mcp_output = QPlainTextEdit()
        self.mcp_output.setReadOnly(True)
        self.mcp_output.setPlaceholderText("MCP 工具调用结果与审计会显示在这里。")
        call_card.body.addWidget(self.mcp_output, 1)
        col.addWidget(call_card, 1)
        return tab

    # ================================================================== agent tab
    def _build_agent_tab(self) -> QWidget:
        """双模型协作（实验）：说明 + 高级配置（可折叠）+ 运行目标与日志。"""
        from perchlm.ui import kit_ui as components

        tab, col = self._tab_shell()

        simple_card = components.Card(
            "双本地模型协作（实验）",
            "主模型使用对话页当前的本地模型，负责拆解任务和汇总；子模型从下面选择，"
            "运行时会自动在后台启动（CPU，2048 上下文），回答完成自动关闭。",
        )
        self.agent_main_lbl = components.label(
            "主模型：使用对话页当前模型（请先在本地模型库启动）", kind="Faint", wrap=True,
        )
        simple_card.add(self.agent_main_lbl)

        model_row = self._row()
        model_row.addWidget(components.label("子模型", kind="Muted"))
        self.subagent_model_cb = QComboBox()
        self.subagent_model_cb.setMinimumContentsLength(10)
        self.subagent_model_cb.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.subagent_model_cb.setToolTip(
            "选一个与主模型不同的本地 GGUF 文本模型；运行时自动在本机空闲端口启动，任务结束自动停止。"
            "选择‘不使用子模型’时，下面的高级多子智能体配置才会生效。"
        )
        model_row.addWidget(self.subagent_model_cb, stretch=1)
        simple_card.add_layout(model_row)

        role_row = self._row()
        role_row.addWidget(components.label("协作角色", kind="Muted"))
        self.subagent_role_cb = QComboBox()
        for key, preset in SIMPLE_ROLE_PRESETS.items():
            self.subagent_role_cb.addItem(str(preset["label"]), key)
        self.subagent_role_cb.setToolTip("资料检索员查本地知识库；复核员检查主模型结论；通用助手执行一般子任务。")
        role_row.addWidget(self.subagent_role_cb, stretch=1)
        simple_card.add_layout(role_row)

        web_row = self._row()
        self.agent_web_search_cb = QCheckBox("联网搜索（查最新信息 / 外部事实）")
        self.agent_web_search_cb.setChecked(True)
        self.agent_web_search_cb.setToolTip(
            "沿用聊天页的检索判别：开启后默认检索；纯问候、代码、翻译、数学、写作等本地豁免才跳过。"
            "会先自动搜索并把来源上下文交给智能体，主/子模型也可以调用 web_search 工具补充搜索。"
        )
        web_row.addWidget(self.agent_web_search_cb)
        web_row.addStretch(1)
        simple_card.add_layout(web_row)
        simple_card.add(components.label(
            "选好子模型后直接输入目标、点“运行智能体”。主模型会自动调用 delegate_task 让子模型做事。"
            "首次启动子模型需要几秒到几十秒。子模型和主模型都在这台电脑上，不经过云端。",
            kind="WarnText", wrap=True,
        ))
        col.addWidget(simple_card)

        self.advanced_toggle_btn = components.button(
            "高级设置：管理多个子智能体 / 手动配置 endpoint", kind="ghost",
        )
        self.advanced_toggle_btn.setStyleSheet("text-align:left; padding-left:4px;")
        self.advanced_toggle_btn.setCheckable(True)
        self.advanced_toggle_btn.toggled.connect(self._on_toggle_advanced_subagents)
        col.addWidget(self.advanced_toggle_btn)

        advanced_card = components.Card(
            "高级：多个子智能体",
            "下面列表里的配置只有在上面“子模型”选择“不使用子模型（单模型/高级配置）”时才会生效。"
            "写操作/命令执行类 MCP 工具不会自动调用。",
        )
        advanced_card.add(components.label(
            "子智能体（示例默认禁用；独立 endpoint 需自行提前启动）", kind="Muted", wrap=True,
        ))
        self.subagent_list = QListWidget()
        self.subagent_list.setMaximumHeight(105)
        self.subagent_list.setToolTip("工具白名单留空时继承主智能体当前安全工具，但始终排除 delegate_task")
        advanced_card.add(self.subagent_list)
        subagent_buttons = self._row()
        subagent_buttons.addWidget(self._btn("添加", self._on_subagent_add))
        subagent_buttons.addWidget(self._btn("编辑", self._on_subagent_edit))
        self.subagent_toggle_btn = self._btn("启用/禁用", self._on_subagent_toggle)
        subagent_buttons.addWidget(self.subagent_toggle_btn)
        subagent_buttons.addWidget(self._btn("删除", self._on_subagent_delete, kind="ghost"))
        subagent_buttons.addWidget(self._btn("刷新", self._refresh_subagents, kind="ghost", icon_name="refresh"))
        subagent_buttons.addStretch(1)
        advanced_card.add_layout(subagent_buttons)
        self.subagent_status_lbl = components.label("", kind="Faint", wrap=True)
        advanced_card.add(self.subagent_status_lbl)
        self.subagent_advanced_panel = advanced_card
        self.subagent_advanced_panel.setVisible(False)
        col.addWidget(self.subagent_advanced_panel)

        run_card = components.Card("运行目标")
        goal_line = self._row()
        goal_line.addWidget(components.label("目标", kind="Muted"))
        self.agent_goal_in = QLineEdit()
        self.agent_goal_in.setPlaceholderText("例如：让资料检索员查一下知识库里……，然后根据结果回答我")
        goal_line.addWidget(self.agent_goal_in, stretch=1)
        run_card.add_layout(goal_line)
        action_row = self._row()
        action_row.addWidget(components.label("最多", kind="Muted"))
        self.agent_steps_sb = QSpinBox()
        self.agent_steps_sb.setRange(1, 12)
        self.agent_steps_sb.setValue(6)
        self.agent_steps_sb.setSuffix(" 步")
        action_row.addWidget(self.agent_steps_sb)
        self.agent_run_btn = self._btn("运行智能体", self._on_agent_run, kind="primary", icon_name="play")
        self.agent_save_btn = self._btn("保存回答为文件", self._on_agent_save)
        self.agent_save_btn.setEnabled(False)
        self.agent_save_btn.setToolTip("把最终回答和本轮联网来源保存成本地 Markdown/文本文件")
        self.agent_manifest_btn = self._btn("查看运行验收报告", self._on_show_run_manifest, kind="ghost")
        self.agent_manifest_btn.setEnabled(False)
        self.agent_manifest_btn.setToolTip("查看契约检查、source_span、证据、产物台账与暂存路径")
        self.agent_stop_btn = self._btn("停止", self._on_agent_stop, kind="ghost", icon_name="stop")
        self.agent_stop_btn.setEnabled(False)
        action_row.addWidget(self.agent_run_btn)
        action_row.addWidget(self.agent_save_btn)
        action_row.addWidget(self.agent_manifest_btn)
        action_row.addWidget(self.agent_stop_btn)
        action_row.addStretch(1)
        run_card.add_layout(action_row)
        run_card.add(components.label(
            "安全告知：脚本以当前 Windows 账户权限在独立暂存区运行（非操作系统沙箱）；"
            "自动执行仅允许 import 白名单内脚本，超出白名单需查看 diff/哈希并确认。",
            kind="WarnText", wrap=True,
        ))
        self.agent_status_lbl = components.label("", kind="AccentText", wrap=True)
        run_card.add(self.agent_status_lbl)
        self.agent_log = QPlainTextEdit()
        self.agent_log.setReadOnly(True)
        self.agent_log.setPlaceholderText("运行后会显示每一步的思考、工具调用、观察结果和最终回答。")
        run_card.body.addWidget(self.agent_log, 1)
        col.addWidget(run_card, 1)
        return tab

    # ================================================================== system tab
    def _build_system_tab(self) -> QWidget:
        """更新与平台：平台信息一张 Card，软件更新一张 Card。"""
        from perchlm.ui import kit_ui as components

        tab, col = self._tab_shell()

        platform_card = components.Card("平台适配与数据目录", "只读信息；目录按钮会用系统文件管理器打开。")
        self.platform_output = QPlainTextEdit()
        self.platform_output.setReadOnly(True)
        self.platform_output.setMaximumHeight(180)
        platform_card.add(self.platform_output)
        platform_btns = self._row()
        platform_btns.addWidget(self._btn("刷新平台信息", self._refresh_platform, kind="primary", icon_name="refresh"))
        platform_btns.addWidget(self._btn("打开扩展文档目录", self._on_open_docs, kind="ghost", icon_name="folder"))
        platform_btns.addWidget(self._btn("打开许可证目录", self._on_open_licenses, kind="ghost", icon_name="folder"))
        logs_btn = self._btn(
            "打开日志目录",
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.center.logs_dir))),
            kind="ghost", icon_name="folder",
        )
        platform_btns.addWidget(logs_btn)
        data_btn = self._btn(
            "打开数据目录",
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.center.base_dir))),
            kind="ghost", icon_name="folder",
        )
        platform_btns.addWidget(data_btn)
        diag_btn = self._btn("一键导出诊断包（脱敏）", self._on_export_diagnostics, icon_name="download")
        diag_btn.setToolTip(
            "把 runs.jsonl 运行事件打包为 zip，自动脱敏 API Key / Bearer / Windows 用户名路径；"
            "并附带本次统计指标。"
        )
        platform_btns.addWidget(diag_btn)
        platform_btns.addStretch(1)
        platform_card.add_layout(platform_btns)
        col.addWidget(platform_card)

        update_card = components.Card(
            "软件更新（仅检查 / 下载校验；手动替换程序）",
            "主程序是 Windows 单文件 exe，运行时不能覆盖自身；本页只下载并校验更新包到指定位置。",
        )
        update_form = QFormLayout()
        update_form.setContentsMargins(0, 0, 0, 0)
        update_form.setSpacing(8)
        self.update_url_in = QLineEdit()
        self.update_url_in.setPlaceholderText("更新清单 JSON 的 URL，例如 https://example.com/update.json")
        self.update_secret_in = QLineEdit()
        self.update_secret_in.setPlaceholderText("演示级 HMAC 校验密钥（可选；正式版应改用非对称签名）")
        update_form.addRow(components.label("更新清单 URL", kind="Muted"), self.update_url_in)
        update_form.addRow(components.label("校验密钥", kind="Muted"), self.update_secret_in)
        update_card.add_layout(update_form)
        upd_row = self._row()
        upd_row.addWidget(self._btn("检查更新", self._on_update_check, kind="primary", icon_name="refresh"))
        self.update_download_btn = self._btn("下载并校验到...", self._on_update_download, icon_name="download")
        self.update_download_btn.setEnabled(False)
        upd_row.addWidget(self.update_download_btn)
        upd_row.addStretch(1)
        update_card.add_layout(upd_row)
        self.update_result = QTextBrowser()
        self.update_result.setPlaceholderText("检查结果会显示在这里。")
        update_card.body.addWidget(self.update_result, 1)
        update_card.add(components.label(
            "说明：真正替换当前程序需要独立安装器/更新进程（待验证）；"
            "更新清单的 HMAC 是演示级校验，不等同于代码签名。",
            kind="WarnText", wrap=True,
        ))
        col.addWidget(update_card, 1)
        return tab

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._refresh_kb()
        self._refresh_plugins()
        self._refresh_mcp()
        self._refresh_subagents()
        self._refresh_simple_subagent_choices()
        self._refresh_platform()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        # 列表变宽/变窄后插件卡片的折行高度会变，跟着重算一次（只调 UI 尺寸，不碰业务）。
        self._relayout_plugin_rows()

    # ================================================================== KB tab

    def _refresh_kb(self) -> None:
        sources = self.center.kb_sources()
        self.kb_path_lbl.setText(
            "知识库数据库：" + str(self.center.kb_dir / "kb.sqlite")
            + "\n导入的文件会复制为索引记录（不修改原文件）。扫描版 PDF 需要先做 OCR，否则会提示。"
        )
        self.kb_list.clear()
        for sp in sources:
            item = QListWidgetItem(Path(sp).name)
            item.setToolTip(sp)
            item.setData(Qt.ItemDataRole.UserRole, sp)
            self.kb_list.addItem(item)
        state = self.center.kb.state
        mode = "BM25 关键词检索（本地向量模型未加载，降级）" if state.degraded else "向量 + BM25 混合检索"
        self.kb_status_lbl.setText(f"已入库文档：{len(sources)} 个 | 检索模式：{mode}")

    def _on_kb_import(self) -> None:
        if self._kb_worker is not None and self._kb_worker.isRunning():
            return
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "导入知识库文档",
            str(self.center.kb_dir),
            "文档 (*.txt *.md *.markdown *.html *.htm *.docx *.pdf);;所有文件 (*.*)",
        )
        if not files:
            return
        self.kb_import_btn.setEnabled(False)
        self.kb_status_lbl.setText("正在导入文档并建立索引...")
        self._kb_worker = _KBImportWorker(self.center, files)
        self._kb_worker.progress.connect(self.kb_status_lbl.setText)
        self._kb_worker.done.connect(self._on_kb_import_done)
        self._kb_worker.start()

    def _on_kb_import_done(self, indexed: object, errors: object) -> None:
        self.kb_import_btn.setEnabled(True)
        indexed_list = indexed if isinstance(indexed, list) else []
        error_list = errors if isinstance(errors, list) else []
        self._refresh_kb()
        message = f"导入完成：成功 {len(indexed_list)} 个，失败 {len(error_list)} 个。"
        if error_list:
            message += "\n\n失败原因：\n" + "\n".join(str(e) for e in error_list[:8])
            QMessageBox.warning(self, "知识库导入结果", message)
        else:
            QMessageBox.information(self, "知识库导入结果", message)

    def _on_kb_delete(self) -> None:
        item = self.kb_list.currentItem()
        if item is None:
            QMessageBox.information(self, "提示", "请先选中一个已入库文档。")
            return
        sp = str(item.data(Qt.ItemDataRole.UserRole) or "")
        if not sp:
            return
        if QMessageBox.question(self, "删除文档", f"从知识库移除索引：\n{sp}\n\n不会删除原文件，确定吗？") != QMessageBox.StandardButton.Yes:
            return
        self.center.delete_kb_file(Path(sp))
        self._refresh_kb()

    def _on_kb_rebuild(self) -> None:
        if self._kb_worker is not None and self._kb_worker.isRunning():
            QMessageBox.information(self, "正在导入", "请等待当前导入任务完成后再重建索引。")
            return
        if QMessageBox.question(self, "重建索引", "将从当前记录的所有源文件重新切块建立索引，可能耗时较长，继续吗？") != QMessageBox.StandardButton.Yes:
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            result = self.center.rebuild_kb()
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "重建失败", str(exc))
            result = None
        finally:
            QApplication.restoreOverrideCursor()
        self._refresh_kb()
        if result is not None:
            QMessageBox.information(self, "重建完成", f"已重建 {result.get('rebuilt', 0)} 个文档，缺失源文件 {result.get('missing', 0)} 个。")

    def _on_kb_search(self) -> None:
        from perchlm.ui.theme import T

        query = self.kb_search_in.text().strip()
        if not query:
            return
        try:
            hits = self.center.kb_search(query, top_k=4)
        except Exception as exc:  # noqa: BLE001
            self.kb_results.setHtml(f"检索失败：{html.escape(str(exc))}")
            return
        if not hits:
            self.kb_results.setHtml(
                f"<p style='color:{T.text3};'>没有命中。可以换一个关键词，或确认已经导入相关文档。</p>"
            )
            return
        parts = [f"<div style='font-family:{T.font};'>"]
        for i, hit in enumerate(hits, 1):
            chunk = hit.chunk
            method = "混合检索" if hit.method == "hybrid_rrf" else "BM25 降级"
            parts.append(
                f"<p><b>[{i}] {html.escape(Path(chunk.source_path).name)}</b>"
                f" <span style='color:{T.text3};'>第 {chunk.page} 页 · {html.escape(chunk.heading or '正文')} · 得分 {hit.score:.3f} · {method}</span><br>"
                f"<span style='color:{T.text2};'>{html.escape(chunk.text)}</span></p>"
            )
        parts.append("</div>")
        self.kb_results.setHtml("".join(parts))

    # ================================================================== plugins tab

    def _plugin_row(self, pid: str, lp) -> QWidget:
        """插件列表项：Kit `PluginRow`（自带 toggled/configure 信号）+ 下方一行 Meta 徽章。

        `PluginRow` 本身就是 `QFrame#Card`，所以卡片外壳直接用 Kit 的，不再套第二层边框。
        """
        from perchlm.ui import kit_ui as components
        from perchlm.ui.components import PluginRow
        from perchlm.ui.theme import T

        perms = "、".join(lp.manifest.permissions) or "无"
        state = "已启用" if lp.enabled else ("加载失败" if lp.last_error else "已禁用")
        tools = lp.context.registered_tools if lp.context else {}
        tool_count = len(tools) or len(lp.manifest.tools or [])

        wrap = QWidget()
        col = QVBoxLayout(wrap)
        col.setContentsMargins(0, 0, 0, 4)
        col.setSpacing(6)

        plugin_row = PluginRow(
            f"{lp.manifest.name}  v{lp.manifest.version}",
            f"{pid} · 工具 {tool_count} 个 · 权限：{perms}" + (f" · {lp.last_error[:60]}" if lp.last_error else ""),
            bool(lp.enabled),
        )
        plugin_row.switch.setToolTip("插件按可信代码在主进程内运行；启用前请确认来源可信。")
        # 接回原有启用/禁用逻辑与「设置」入口（业务仍在 ExtensionsPage）。
        plugin_row.toggled.connect(lambda checked, plugin_id=pid: self._on_plugin_toggle(plugin_id, bool(checked)))
        plugin_row.configure.connect(lambda plugin_id=pid: self._on_plugin_configure(plugin_id))
        col.addWidget(plugin_row)

        # 徽章信息（权限 / 可信代码 / 状态）保留在卡片下方的一行 Meta 里。
        meta = QHBoxLayout()
        meta.setContentsMargins(18, 0, 18, 0)
        meta.setSpacing(6)
        meta.addWidget(components.Badge("可信代码", "warn"))
        meta.addWidget(components.Badge(f"权限：{perms}", "neutral"))
        meta.addWidget(components.Badge(state, "ok" if lp.enabled else "muted"))
        meta.addStretch(1)
        meta.addWidget(components.label(f"工具 {tool_count} 个", kind="Faint"))
        col.addLayout(meta)

        wrap.plugin_row = plugin_row  # 供列表选中描边使用（不依赖 Kit 内部实现）
        wrap.layout().activate()
        return wrap

    def _on_plugin_toggle(self, plugin_id: str, checked: bool) -> None:
        """`PluginRow.toggled` → 原启用/禁用逻辑；失败时刷新回真实状态并提示。"""
        if not plugin_id:
            return
        ok = True
        try:
            if checked:
                ok = bool(self.center.plugins.enable(plugin_id))
            else:
                self.center.plugins.disable(plugin_id)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "插件操作失败", str(exc))
            ok = False
        self._refresh_plugins()
        if checked and not ok:
            QMessageBox.warning(self, "插件操作失败", "插件加载失败，详情见上方状态。")

    def _on_plugin_configure(self, plugin_id: str) -> None:
        """`PluginRow.configure` → 原「设置」入口：选中该插件，并把光标送到它的工具测试区。"""
        if not plugin_id:
            return
        for row_index in range(self.plugin_list.count()):
            item = self.plugin_list.item(row_index)
            if str(item.data(Qt.ItemDataRole.UserRole) or "") == plugin_id:
                self.plugin_list.setCurrentRow(row_index)
                break
        for index in range(self.plugin_tool_cb.count()):
            if str(self.plugin_tool_cb.itemText(index)).startswith(plugin_id + " · "):
                self.plugin_tool_cb.setCurrentIndex(index)
                break
        self.plugin_tool_cb.setFocus()

    def _mark_selected_plugin(self, *_args) -> None:
        """列表项被卡片完全覆盖，用卡片描边代替原生选中高亮（颜色只取 token）。"""
        from perchlm.ui.theme import T

        selected = self._selected_plugin_id() if hasattr(self, "plugin_list") else ""
        for pid, wrap in getattr(self, "_plugin_rows", {}).items():
            plugin_row = getattr(wrap, "plugin_row", None)
            if plugin_row is None:
                continue
            plugin_row.setStyleSheet(
                f"QFrame#Card{{border:1px solid {T.accent};}}" if pid == selected else ""
            )

    def _relayout_plugin_rows(self) -> None:
        """按列表当前宽度重算卡片高度：描述折行的插件卡不会被裁切。"""
        if not hasattr(self, "plugin_list") or getattr(self, "_relayout_guard", False):
            return
        # setMinimumHeight 会再触发一次 resizeEvent，这里加个重入标记，避免自激。
        self._relayout_guard = True
        try:
            width = max(240, self.plugin_list.viewport().width() - 6)
            total = 0
            for index in range(self.plugin_list.count()):
                item = self.plugin_list.item(index)
                widget = self.plugin_list.itemWidget(item)
                if widget is None:
                    continue
                # 折行标签的 heightForWidth 可能小于自然高度，两者取大，避免下方 Meta 行被裁掉。
                height = max(widget.sizeHint().height(), widget.heightForWidth(width))
                if item.sizeHint().height() != height:
                    item.setSizeHint(QSize(item.sizeHint().width(), height))
                total += item.sizeHint().height()
            self.plugin_list.doItemsLayout()
            # 让列表至少放得下已安装的卡片（最多 420px，再多就走列表内滚动）。
            spacing = self.plugin_list.spacing()
            needed = total + spacing * max(0, self.plugin_list.count() - 1) + 14
            self.plugin_list.setMinimumHeight(min(420, max(170, needed)))
        finally:
            self._relayout_guard = False

    def _refresh_plugins(self) -> None:
        self.plugin_path_lbl.setText(
            "插件目录：" + str(self.center.plugins_dir)
            + "\n启用/禁用状态会自动保存；下次启动时恢复已启用的插件。"
        )
        current_id = self._selected_plugin_id()
        self.plugin_list.clear()
        self._plugin_rows = {}
        for pid, lp in sorted(self.center.plugins.plugins.items()):
            state = "已启用" if lp.enabled else ("加载失败" if lp.last_error else "已禁用")
            perms = "、".join(lp.manifest.permissions) or "无"
            text = f"{lp.manifest.name}（{pid}）v{lp.manifest.version}  |  {state}  |  权限：{perms}"
            if lp.last_error:
                text += f"  |  {lp.last_error[:80]}"
            # 列表项本身由 Kit 卡片行绘制；文本只留作提示，避免叠在卡片下面透出来。
            item = QListWidgetItem("")
            item.setData(Qt.ItemDataRole.UserRole, pid)
            item.setToolTip(text + "\n" + str(lp.plugin_dir))
            row = self._plugin_row(pid, lp)
            hint = row.sizeHint()
            item.setSizeHint(QSize(max(0, hint.width()), max(72, hint.height())))
            self.plugin_list.addItem(item)
            self.plugin_list.setItemWidget(item, row)
            self._plugin_rows[pid] = row
            if pid == current_id:
                self.plugin_list.setCurrentItem(item)
        self._mark_selected_plugin()
        has_plugins = bool(self._plugin_rows)
        self.plugin_list.setVisible(has_plugins)
        self.plugin_empty.setVisible(not has_plugins)
        QTimer.singleShot(0, self._relayout_plugin_rows)

        current = self.plugin_tool_cb.currentData()
        self.plugin_tool_cb.blockSignals(True)
        self.plugin_tool_cb.clear()
        for pid, lp in sorted(self.center.plugins.plugins.items()):
            if lp.enabled and lp.context:
                for tool_name in sorted(lp.context.registered_tools):
                    self.plugin_tool_cb.addItem(f"{pid} · {tool_name}", tool_name)
        idx = self.plugin_tool_cb.findData(current) if current else -1
        if idx >= 0:
            self.plugin_tool_cb.setCurrentIndex(idx)
        self.plugin_tool_cb.blockSignals(False)
        self._on_plugin_tool_changed()

    def _selected_plugin_id(self) -> str:
        item = self.plugin_list.currentItem()
        return str(item.data(Qt.ItemDataRole.UserRole) or "") if item is not None else ""

    def _confirm_plugin_permissions(self, manifest) -> bool:
        perms = "、".join(manifest.permissions) or "无"
        return (
            QMessageBox.question(
                self,
                "确认插件权限",
                f"安装插件：{manifest.name}（{manifest.id}）v{manifest.version}\n\n"
                f"声明的权限：{perms}\n\n"
                "插件会以当前用户权限在本机执行 Python 代码。只安装来自可信来源的插件。\n\n是否允许安装？",
            )
            == QMessageBox.StandardButton.Yes
        )

    def _install_plugin(self, path: Path, *, enable: bool = False) -> Optional[str]:
        try:
            manifest = self.center.plugins.install(path, confirm_permissions=self._confirm_plugin_permissions)
            if enable:
                ok = self.center.plugins.enable(manifest.id)
                if not ok:
                    lp = self.center.plugins.plugins.get(manifest.id)
                    QMessageBox.warning(self, "启用失败", (lp.last_error if lp else "插件加载失败") or "插件加载失败")
            self._refresh_plugins()
            return manifest.id
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "插件安装失败", str(exc))
            return None

    def _on_plugin_install_dir(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "选择插件目录", str(self.center.plugins_dir))
        if folder:
            self._install_plugin(Path(folder))

    def _on_plugin_install_zip(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "选择插件 ZIP", "", "插件压缩包 (*.zip);;所有文件 (*.*)")
        if path:
            self._install_plugin(Path(path))

    def _on_plugin_install_example(self) -> None:
        example = self.center.example_plugin_dir()
        if not example.exists():
            QMessageBox.warning(self, "示例缺失", f"没有找到内置示例插件：\n{example}")
            return
        pid = self._install_plugin(example, enable=True)
        if pid:
            QMessageBox.information(self, "示例插件已安装", f"计算器插件已安装并启用（{pid}），可以在下方“工具测试”里调用 calc_eval。")

    def _on_plugin_enable(self) -> None:
        pid = self._selected_plugin_id()
        if not pid:
            QMessageBox.information(self, "提示", "请先选中一个插件。")
            return
        if not self.center.plugins.enable(pid):
            lp = self.center.plugins.plugins.get(pid)
            QMessageBox.warning(self, "启用失败", (lp.last_error if lp else "插件加载失败") or "插件加载失败")
        self._refresh_plugins()

    def _on_plugin_disable(self) -> None:
        pid = self._selected_plugin_id()
        if pid:
            self.center.plugins.disable(pid)
            self._refresh_plugins()

    def _on_plugin_uninstall(self) -> None:
        pid = self._selected_plugin_id()
        if not pid:
            QMessageBox.information(self, "提示", "请先选中一个插件。")
            return
        if QMessageBox.question(self, "卸载插件", f"确定卸载插件 {pid} 并删除其安装目录吗？") == QMessageBox.StandardButton.Yes:
            self.center.plugins.uninstall(pid)
            self._refresh_plugins()

    def _on_plugin_tool_changed(self) -> None:
        tool_name = self.plugin_tool_cb.currentData()
        if tool_name == "calc_eval":
            self.plugin_args_in.setText('{"expression":"(12 + 8) * 3"}')
        elif tool_name:
            self.plugin_args_in.setText("{}")

    def _on_plugin_call_tool(self) -> None:
        tool_name = self.plugin_tool_cb.currentData()
        if not tool_name:
            QMessageBox.information(self, "提示", "没有已启用的插件工具。请先安装并启用插件。")
            return
        try:
            args = json.loads(self.plugin_args_in.text().strip() or "{}")
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "参数错误", f"参数必须是合法 JSON：{exc}")
            return
        if not isinstance(args, dict):
            QMessageBox.warning(self, "参数错误", "参数必须是 JSON 对象。")
            return
        result = self.center.plugins.call_plugin_tool(str(tool_name), args)
        self.plugin_output.setPlainText(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        self._refresh_plugins()

    # ================================================================== MCP tab

    def _refresh_mcp(self) -> None:
        self.mcp_path_lbl.setText("MCP 配置文件：" + str(self.center.mcp_config_file))
        self.mcp_list.clear()
        for rec in self.center.mcp_servers:
            client = self.center.mcp.clients.get(rec.server_id)
            if client is not None:
                status = f"已启动 · {len(client.tools)} 个工具"
            else:
                status = "未启动"
            target = rec.url if rec.transport == "http" else " ".join(rec.command)[:100]
            item = QListWidgetItem(f"{rec.name}（{rec.server_id}） | {rec.transport} | {status}\n  {target}")
            item.setData(Qt.ItemDataRole.UserRole, rec.server_id)
            item.setToolTip(str(rec))
            self.mcp_list.addItem(item)

        self.mcp_tool_cb.clear()
        for server_id, client in sorted(self.center.mcp.clients.items()):
            for tool_name, spec in sorted(client.tools.items()):
                risk = "只读" if spec.risk_level == ToolRiskLevel.READ_ONLY else "高风险·需确认"
                self.mcp_tool_cb.addItem(f"{server_id} · {tool_name}  [{risk}]", (server_id, tool_name))

    def _selected_mcp_id(self) -> str:
        item = self.mcp_list.currentItem()
        return str(item.data(Qt.ItemDataRole.UserRole) or "") if item is not None else ""

    def _on_mcp_add(self) -> None:
        dlg = _AddMcpServerDialog(self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.record is not None:
            self.center.add_mcp_server(dlg.record)
            self._refresh_mcp()

    def _on_mcp_add_self(self) -> None:
        if getattr(sys, "frozen", False):
            # 不再需要单独的 MCP exe：主程序自身通过参数进入 stdio 服务模式
            command = [str(Path(sys.executable).resolve()), "--mcp-server"]
        else:
            script = resource_root() / "mcp_server.py"
            if not script.exists():
                QMessageBox.information(self, "未找到本机 MCP 服务", f"没有找到 {script}")
                return
            command = [sys.executable, str(script)]
        self.center.add_mcp_server(
            McpServerRecord(
                server_id="perchlm_self",
                name="PerchLM 本机 MCP",
                transport="stdio",
                command=command,
            )
        )
        self._refresh_mcp()
        QMessageBox.information(
            self,
            "已添加",
            "已登记本地 MCP 服务（kb_search / chat）。在列表中选中并点“启动选中”后即可在工具列表调用。",
        )

    def _on_mcp_delete(self) -> None:
        sid = self._selected_mcp_id()
        if not sid:
            QMessageBox.information(self, "提示", "请先选中一个 MCP 服务器配置。")
            return
        if QMessageBox.question(self, "删除配置", f"删除 MCP 服务器配置 {sid}？（正在运行的实例会先停止）") != QMessageBox.StandardButton.Yes:
            return
        self.center.stop_mcp_server(sid)
        self.center.mcp_servers = [r for r in self.center.mcp_servers if r.server_id != sid]
        self.center.save_mcp_servers()
        self._refresh_mcp()

    def _on_mcp_start(self) -> None:
        sid = self._selected_mcp_id()
        if not sid:
            QMessageBox.information(self, "提示", "请先选中一个 MCP 服务器配置。")
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        self.mcp_status_lbl.setText(f"正在连接 {sid} ...")
        QApplication.processEvents()
        try:
            tools = self.center.start_mcp_server(sid, confirm_callback=self._confirm_mcp_tool)
            self.mcp_status_lbl.setText(f"{sid} 已启动，加载 {len(tools)} 个工具。")
        except Exception as exc:  # noqa: BLE001
            self.mcp_status_lbl.setText(f"{sid} 启动失败。")
            QMessageBox.warning(self, "MCP 启动失败", str(exc))
        finally:
            QApplication.restoreOverrideCursor()
        self._refresh_mcp()

    def _on_mcp_stop(self) -> None:
        sid = self._selected_mcp_id()
        if sid:
            self.center.stop_mcp_server(sid)
            self._refresh_mcp()

    def _on_mcp_stop_all(self) -> None:
        self.center.stop_all_mcp()
        self._refresh_mcp()

    def _confirm_mcp_tool(self, tool_name: str, arguments: Dict[str, Any]) -> bool:
        args_text = json.dumps(arguments, ensure_ascii=False, indent=2, default=str)[:800]
        return (
            QMessageBox.question(
                self,
                "确认 MCP 工具调用",
                f"工具「{tool_name}」属于写操作或命令执行类，是否允许执行？\n\n参数：\n{args_text}",
            )
            == QMessageBox.StandardButton.Yes
        )

    def _on_mcp_call_tool(self) -> None:
        data = self.mcp_tool_cb.currentData()
        if not data:
            QMessageBox.information(self, "提示", "没有已启动的 MCP 工具。请先启动一个 MCP 服务器。")
            return
        server_id, tool_name = data
        client = self.center.mcp.clients.get(server_id)
        if client is None:
            QMessageBox.warning(self, "未启动", f"MCP 服务器 {server_id} 未启动。")
            return
        try:
            args = json.loads(self.mcp_args_in.text().strip() or "{}")
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "参数错误", f"参数必须是合法 JSON：{exc}")
            return
        if not isinstance(args, dict):
            QMessageBox.warning(self, "参数错误", "参数必须是 JSON 对象。")
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        self.mcp_status_lbl.setText(f"正在调用 {server_id} · {tool_name} ...")
        QApplication.processEvents()
        try:
            result = client.call_tool(str(tool_name), args)
        except Exception as exc:  # noqa: BLE001
            result = {"ok": False, "error": str(exc)}
        finally:
            QApplication.restoreOverrideCursor()
        self.mcp_output.setPlainText(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        self.mcp_status_lbl.setText("调用完成。" if result.get("ok") else "调用失败或被拒绝。")
        self._refresh_mcp()

    # ================================================================== agent tab

    def _on_toggle_advanced_subagents(self, checked: bool) -> None:
        self.subagent_advanced_panel.setVisible(bool(checked))

    def _refresh_simple_subagent_choices(self) -> None:
        if not hasattr(self, "subagent_model_cb"):
            return
        current = self.subagent_model_cb.currentData() or ""
        active = ""
        if self.active_model_path_provider is not None:
            try:
                active = str(self.active_model_path_provider() or "")
            except Exception:
                active = ""
        choices: List[Tuple[str, str]] = []
        if self.local_model_list_provider is not None:
            try:
                for label, path in self.local_model_list_provider() or []:
                    if not path:
                        continue
                    if looks_like_vision_model(Path(path)):
                        continue
                    if active and str(path) == active:
                        continue
                    choices.append((str(label), str(path)))
            except Exception:
                choices = []

        first_run = not self._simple_choices_initialized
        self.subagent_model_cb.blockSignals(True)
        self.subagent_model_cb.clear()
        self.subagent_model_cb.addItem("不使用子模型（单模型/高级配置）", "")
        for label, path in choices:
            self.subagent_model_cb.addItem(f"{label}（本地）", path)
        advanced_enabled = any(agent.enabled for agent in self._subagents)
        idx = self.subagent_model_cb.findData(current) if current else -1
        if (
            idx < 0
            and first_run
            and not advanced_enabled
            and self.subagent_model_cb.count() > 1
        ):
            idx = 1
        if idx < 0:
            idx = 0
        self.subagent_model_cb.setCurrentIndex(idx)
        self.subagent_model_cb.blockSignals(False)
        self._simple_choices_initialized = True

        if choices:
            self.subagent_model_cb.setToolTip(
                "选一个与主模型不同的本地 GGUF 文本模型；运行时自动在本机空闲端口启动（CPU），任务结束自动停止。"
            )
        else:
            self.subagent_model_cb.setToolTip(
                "没有找到第二个本地文本 GGUF 模型；请先在模型市场下载另一个模型，或使用下面的高级配置。"
            )
        if active:
            self.agent_main_lbl.setText(f"主模型：{Path(active).name}（对话页当前模型）")
        else:
            self.agent_main_lbl.setText("主模型：未选择 / 未启动（请先在本地模型库启动一个模型）")

    def _refresh_subagents(self) -> None:
        selected = self._selected_subagent_id() if hasattr(self, "subagent_list") else ""
        self._subagents = self.subagent_store.load()
        self.subagent_list.clear()
        selected_row = -1
        enabled_count = 0
        for row, agent in enumerate(self._subagents):
            if agent.enabled:
                enabled_count += 1
            endpoint = "独立接口" if agent.endpoint_url else "复用当前模型"
            tools = "、".join(agent.tools) if agent.tools else "继承安全工具"
            item = QListWidgetItem(
                f"{agent.name}（{agent.id}） | {'已启用' if agent.enabled else '已禁用'} | "
                f"{agent.max_steps} 步 / {agent.timeout_seconds} 秒 | {endpoint}\n  工具：{tools}"
            )
            item.setData(Qt.ItemDataRole.UserRole, agent.id)
            self.subagent_list.addItem(item)
            if agent.id == selected:
                selected_row = row
        if selected_row >= 0:
            self.subagent_list.setCurrentRow(selected_row)
        status = (
            f"配置：{self.subagent_store.config_path} | 已启用 {enabled_count} 个；"
            "没有已启用子智能体时按原单智能体运行。"
        )
        if self.subagent_store.last_errors:
            status += "\n" + "；".join(self.subagent_store.last_errors)
        self.subagent_status_lbl.setText(status)

    def _selected_subagent_id(self) -> str:
        item = self.subagent_list.currentItem() if hasattr(self, "subagent_list") else None
        return str(item.data(Qt.ItemDataRole.UserRole) or "") if item is not None else ""

    def _selected_subagent(self) -> Optional[SubagentConfig]:
        agent_id = self._selected_subagent_id()
        return next((agent for agent in self._subagents if agent.id == agent_id), None)

    def _save_subagents(self) -> bool:
        try:
            self.subagent_store.save(self._subagents)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "保存失败", str(exc))
            self._refresh_subagents()
            return False
        self._refresh_subagents()
        return True

    def _on_subagent_add(self) -> None:
        dialog = _SubagentDialog(parent=self)
        if dialog.exec() != QDialog.DialogCode.Accepted or dialog.agent is None:
            return
        if any(agent.id == dialog.agent.id for agent in self._subagents):
            QMessageBox.warning(self, "ID 重复", f"子智能体 ID {dialog.agent.id} 已存在。")
            return
        self._subagents.append(dialog.agent)
        self._save_subagents()

    def _on_subagent_edit(self) -> None:
        current = self._selected_subagent()
        if current is None:
            QMessageBox.information(self, "提示", "请先选中一个子智能体。")
            return
        dialog = _SubagentDialog(current, self)
        if dialog.exec() != QDialog.DialogCode.Accepted or dialog.agent is None:
            return
        index = self._subagents.index(current)
        self._subagents[index] = dialog.agent
        self._save_subagents()

    def _on_subagent_toggle(self) -> None:
        current = self._selected_subagent()
        if current is None:
            QMessageBox.information(self, "提示", "请先选中一个子智能体。")
            return
        current.enabled = not current.enabled
        self._save_subagents()

    def _on_subagent_delete(self) -> None:
        current = self._selected_subagent()
        if current is None:
            QMessageBox.information(self, "提示", "请先选中一个子智能体。")
            return
        if QMessageBox.question(
            self,
            "删除子智能体",
            f"确定删除 {current.name}（{current.id}）的配置吗？",
        ) != QMessageBox.StandardButton.Yes:
            return
        self._subagents.remove(current)
        self._save_subagents()

    def _on_subagent_event(self, event: object) -> None:
        if not isinstance(event, dict):
            return
        kind = str(event.get("type") or "")
        name = str(event.get("agent_name") or event.get("agent_id") or "子智能体")
        if kind == "notice":
            self.agent_log.appendPlainText("⚙ " + str(event.get("text") or ""))
            return
        if kind == "started":
            self.agent_status_lbl.setText(f"正在等待子智能体 {name} ...")
            self.agent_log.appendPlainText(f"  ↳ 委派给 {name}\n    任务：{event.get('task', '')}")
            self.agent_log.appendPlainText("")
            return
        if kind == "step":
            trace = event.get("step")
            step = int(getattr(trace, "step_index", 0) or 0)
            thought = str(getattr(trace, "thought", "") or "")
            tool_name = getattr(trace, "tool_name", None)
            tool_args = getattr(trace, "tool_args", None)
            observation = str(getattr(trace, "observation", "") or "")
            duration = float(getattr(trace, "duration_ms", 0.0) or 0.0)
            ok = bool(getattr(trace, "ok", True))
            lines = [f"    子步骤 {step}（{duration:.0f} ms，{'成功' if ok else '失败'}）"]
            if thought:
                lines.append("      思考：" + thought)
            if tool_name:
                args_text = json.dumps(tool_args or {}, ensure_ascii=False, default=str)
                lines.append(f"      工具：{tool_name}  参数：{args_text}")
            if observation:
                lines.append("      观察/回答：" + observation)
            self.agent_log.appendPlainText("\n".join(lines))
            return
        if kind == "finished":
            ok = bool(event.get("ok"))
            duration = float(event.get("duration_ms", 0.0) or 0.0)
            self.agent_log.appendPlainText(
                f"  ↳ {name}{'完成' if ok else '失败'}，耗时 {duration / 1000.0:.2f} 秒"
            )
            detail = str((event.get("result") or "") if ok else (event.get("error") or "未知错误"))
            if detail:
                self.agent_log.appendPlainText("    " + ("返回摘要：" if ok else "错误：") + detail)
            self.agent_log.appendPlainText("")
            self.agent_status_lbl.setText("子智能体已返回，等待主智能体继续处理...")

    def _agent_budget_kwargs(self) -> Dict[str, int]:
        """按对话页当前模型的上下文能力算提示词/输出预算（P1-1）。"""
        try:
            path = (
                str(self.active_model_path_provider() or "")
                if self.active_model_path_provider is not None
                else ""
            )
            if not path:
                return {}
            caps = detect_model_capabilities(path)
            budget = resolve_agent_budget(
                caps,
                runtime_context_size=int(getattr(self.app_config, "runtime_context_size", 0) or 0),
                runtime_prompt_budget=int(getattr(self.app_config, "runtime_prompt_budget", 0) or 0),
                runtime_max_output_tokens=int(getattr(self.app_config, "runtime_max_output_tokens", 0) or 0),
            )
            return {
                "prompt_char_budget": int(budget.prompt_chars),
                "max_output_tokens": int(budget.max_tokens),
            }
        except Exception:
            return {}

    def _on_agent_run(self) -> None:
        if self._agent_worker is not None and self._agent_worker.isRunning():
            return
        goal = self.agent_goal_in.text().strip()
        if not goal:
            QMessageBox.information(self, "提示", "请先输入智能体目标。")
            return
        if self.model_endpoint_provider is None:
            QMessageBox.warning(self, "接口不可用", "没有配置模型接口提供器。")
            return
        endpoint, api_key = self.model_endpoint_provider()
        endpoint = (endpoint or "").strip()
        if not endpoint:
            QMessageBox.information(self, "还没有模型", "请先在“对话”页选择并启动本地模型，再运行智能体。")
            return
        self._refresh_simple_subagent_choices()
        self._last_agent_answer = ""
        self._last_agent_goal = goal
        self._last_agent_search_query = ""
        self._last_agent_search_results = []
        self.agent_save_btn.setEnabled(False)
        simple_model = str(self.subagent_model_cb.currentData() or "")
        simple_role = str(self.subagent_role_cb.currentData() or "researcher")
        if simple_model and self.app_config is None:
            QMessageBox.warning(self, "配置不可用", "没有拿到应用配置，无法自动启动子模型。")
            return
        if simple_model and not Path(simple_model).is_file():
            QMessageBox.warning(self, "子模型不存在", f"找不到子模型文件：\n{simple_model}")
            return

        self.agent_log.clear()
        if simple_model:
            self.agent_log.appendPlainText(
                f"正在启动子模型（本地 CPU）：{Path(simple_model).name}\n"
                "首次加载可能需要几十秒，请稍等..."
            )
            self.agent_status_lbl.setText("正在启动子模型...")
        else:
            self.agent_status_lbl.setText("正在准备工具与智能体循环...")
        self._agent_worker = _AgentWorker(
            self.center,
            endpoint,
            api_key or "",
            goal,
            int(self.agent_steps_sb.value()),
            app_config=self.app_config,
            simple_subagent_model=simple_model,
            simple_role=simple_role,
            web_search_enabled=bool(self.agent_web_search_cb.isChecked()),
            current_request=goal,
            model_path=(
                str(self.active_model_path_provider() or "")
                if self.active_model_path_provider is not None else ""
            ),
            **self._agent_budget_kwargs(),
        )
        self._agent_worker.tools_sig.connect(self._on_agent_tools)
        self._agent_worker.search_sig.connect(self._on_agent_search)
        self._agent_worker.step_sig.connect(self._on_agent_step)
        self._agent_worker.subagent_sig.connect(self._on_subagent_event)
        self._agent_worker.done_sig.connect(self._on_agent_done)
        self._agent_worker.error_sig.connect(self._on_agent_failed)
        self.agent_run_btn.setEnabled(False)
        self.agent_stop_btn.setEnabled(True)
        self.agent_status_lbl.setText(
            "正在启动子模型并准备智能体..." if simple_model else "智能体运行中..."
        )
        self._agent_worker.start()

    def _on_agent_tools(self, names: object) -> None:
        tool_names = [str(name) for name in (names or [])]
        self.agent_log.appendPlainText(
            "可用工具：" + ("、".join(tool_names) if tool_names else "无（只能直接回答）")
        )
        self.agent_log.appendPlainText("")
        self.agent_status_lbl.setText("智能体运行中...")

    def _on_agent_search(self, result: object) -> None:
        if not isinstance(result, dict):
            return
        self._last_agent_search_query = str(result.get("query") or "")
        self._last_agent_search_results = list(result.get("results") or [])
        if result.get("skipped"):
            self.agent_log.appendPlainText(
                "联网判断：这是本地任务/问候，按检索计划跳过联网。\n"
            )
            return
        query = str(result.get("query") or "")
        if result.get("error"):
            self.agent_log.appendPlainText(
                f"联网搜索（{query}）：没有可用结果，已把“不得编造”的约束交给智能体。\n"
                f"原因：{result.get('error')}\n"
            )
            return
        results = result.get("results") or []
        lines = [f"联网搜索已执行：{query}（{len(results)} 条结果）"]
        if result.get("fallback"):
            lines.append("（严格相关性过滤未命中：使用搜索排名靠前的结果，相关性可能较低）")
        for i, item in enumerate(results[:5], 1):
            title = str(getattr(item, "title", "") or "")
            url = str(getattr(item, "url", "") or "")
            lines.append(f"[{i}] {title} | {url}")
        lines.append("")
        self.agent_log.appendPlainText("\n".join(lines))

    def _on_agent_step(self, trace: object) -> None:
        step = int(getattr(trace, "step_index", 0) or 0)
        thought = str(getattr(trace, "thought", "") or "")
        tool_name = getattr(trace, "tool_name", None)
        tool_args = getattr(trace, "tool_args", None)
        observation = str(getattr(trace, "observation", "") or "")
        ok = bool(getattr(trace, "ok", True))
        duration = float(getattr(trace, "duration_ms", 0.0) or 0.0)
        lines = [f"—— 第 {step} 步（{duration:.0f} ms，{'成功' if ok else '失败'}）——"]
        if thought:
            lines.append("思考：" + thought)
        if tool_name:
            lines.append(f"工具：{tool_name}  参数：{json.dumps(tool_args or {}, ensure_ascii=False, default=str)}")
        else:
            lines.append("未调用工具（最终回答）")
        lines.append("观察/回答：" + observation)
        self.agent_log.appendPlainText("\n".join(lines))
        self.agent_log.appendPlainText("")

    def _on_agent_done(self, result: object) -> None:
        self.agent_run_btn.setEnabled(True)
        self.agent_stop_btn.setEnabled(False)
        final_answer = str(getattr(result, "final_answer", "") or "")
        reason = str(getattr(result, "stopped_reason", "") or "completed")
        self.agent_log.appendPlainText("========== 最终回答 ==========")
        self.agent_log.appendPlainText(final_answer or "（空）")
        self.agent_log.appendPlainText(f"结束原因：{reason}")
        self.agent_status_lbl.setText("智能体已完成。" if reason == "completed" else f"智能体已结束：{reason}")
        self._last_agent_answer = final_answer.strip()
        self.agent_save_btn.setEnabled(bool(self._last_agent_answer))
        self._last_run_manifest_path = str(getattr(result, "run_manifest_path", "") or "")
        self.agent_manifest_btn.setEnabled(bool(self._last_run_manifest_path))
        if self._last_run_manifest_path:
            self.agent_log.appendPlainText(f"运行验收报告：{self._last_run_manifest_path}")

    def _on_show_run_manifest(self) -> None:
        """打开 run_manifest 检查证据视图（含 source_span）。"""
        from perchlm.core.services import RunController
        from perchlm.ui.pages.run_manifest_dialog import RunManifestDialog

        path = str(getattr(self, "_last_run_manifest_path", "") or "")
        manifest = RunController().load_manifest(path) if path else None
        if not manifest:
            QMessageBox.information(self, "暂无验收报告", "请先运行一次项目/智能体任务。")
            return
        manifest["_source_path"] = path
        dialog = RunManifestDialog(manifest, parent=self)
        dialog.exec()

    def _on_agent_failed(self, error: str) -> None:
        self.agent_run_btn.setEnabled(True)
        self.agent_stop_btn.setEnabled(False)
        self._last_agent_answer = ""
        self.agent_save_btn.setEnabled(False)
        self.agent_log.appendPlainText("智能体运行出错：" + error)
        self.agent_status_lbl.setText("智能体运行出错。")

    def _on_agent_save(self) -> None:
        if not self._last_agent_answer:
            QMessageBox.information(self, "没有可保存的回答", "请先运行一次智能体，等它给出最终回答。")
            return
        stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
        path, _ = QFileDialog.getSaveFileName(
            self,
            "保存最终回答",
            f"PerchLM_报告_{stamp}.md",
            "Markdown 文件 (*.md);;文本文件 (*.txt)",
        )
        if not path:
            return
        lines = [
            "# PerchLM 双模型协作结果",
            "",
            f"- 生成时间：{dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
            f"- 目标：{self._last_agent_goal}",
            "",
            "## 最终回答",
            "",
            self._last_agent_answer,
            "",
        ]
        if self._last_agent_search_query:
            lines += ["## 联网搜索", "", f"搜索词：{self._last_agent_search_query}", ""]
            if self._last_agent_search_results:
                for i, item in enumerate(self._last_agent_search_results[:8], 1):
                    title = str(getattr(item, "title", "") or "")
                    url = str(getattr(item, "url", "") or "")
                    lines.append(f"[{i}] {title}")
                    lines.append(f"    {url}")
                    lines.append("")
            else:
                lines += ["本轮没有可用的联网结果。", ""]
        try:
            Path(path).write_text("\n".join(lines), encoding="utf-8")
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "保存失败", str(exc))
            return
        QMessageBox.information(self, "已保存", f"报告已保存到：\\n{path}")

    def _on_agent_stop(self) -> None:
        if self._agent_worker is not None and self._agent_worker.isRunning():
            self._agent_worker.abort()
            self.agent_status_lbl.setText("正在中止（当前模型调用返回后会结束）...")
            self.agent_stop_btn.setEnabled(False)

    def shutdown_agent(self) -> None:
        """关闭窗口时尽量停掉正在运行的智能体和自动启动的子模型服务。"""
        worker = self._agent_worker
        if worker is not None and worker.isRunning():
            worker.abort()
            server = getattr(worker, "local_server", None)
            if server is not None:
                try:
                    server.stop()
                except Exception:
                    pass
            try:
                worker.wait(2500)
            except Exception:
                pass

    # ================================================================== system tab

    def _refresh_platform(self) -> None:
        try:
            summary = self.center.platform_summary()
        except Exception as exc:  # noqa: BLE001
            self.platform_output.setPlainText(f"平台信息读取失败：{exc}")
            return
        self.platform_output.setPlainText(
            f"数据根目录：{summary['base_dir']}\n"
            f"知识库数据库：{summary['kb_db']}\n"
            f"插件目录：{summary['plugins_dir']}\n\n"
            f"加速器建议：{json.dumps(summary['accelerator'], ensure_ascii=False, indent=2)}\n"
            f"沙箱提示：{json.dumps(summary['sandbox'], ensure_ascii=False, indent=2)}\n\n"
            "PerchLM 主程序当前仅提供 Windows 便携版；macOS/Linux 安装包、代码签名/公证尚未产出（待验证）。"
            "GPU（CUDA/ROCm/Metal）与多模型兼容性未完成全量实机验证；不同硬件的表现可能不同。"
        )

    def _on_open_docs(self) -> None:
        docs_dir = resource_root() / "docs"
        if not docs_dir.exists():
            QMessageBox.information(self, "文档目录", f"未找到文档目录：\n{docs_dir}")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(docs_dir)))

    def _on_export_diagnostics(self) -> None:
        stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
        out, _ = QFileDialog.getSaveFileName(
            self, "导出诊断包", f"PerchLM_诊断包_{stamp}.zip", "ZIP 压缩包 (*.zip)"
        )
        if not out:
            return
        try:
            recorder = RunRecorder()
            path = recorder.export_bundle(Path(out))
            metrics = compute_metrics(recorder.load_recent())
            QMessageBox.information(
                self,
                "诊断包已导出",
                f"已导出脱敏诊断包：\n{path}\n\n{format_metrics_summary(metrics)}",
            )
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "导出失败", str(exc))

    def _on_open_licenses(self) -> None:
        licenses_dir = resource_root() / "licenses"
        if not licenses_dir.exists():
            QMessageBox.information(self, "许可证目录", f"未找到许可证目录：\n{licenses_dir}")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(licenses_dir)))

    def _load_updater_settings(self) -> None:
        settings = self.center.load_updater_settings()
        self.update_url_in.setText(settings.get("manifest_url", ""))
        self.update_secret_in.setText(settings.get("verify_secret", ""))

    def _on_update_check(self) -> None:
        url = self.update_url_in.text().strip()
        secret = self.update_secret_in.text().strip()
        self.center.save_updater_settings(url, secret)
        if not url:
            QMessageBox.information(self, "提示", "请先填写更新清单 URL。")
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        self.update_result.setHtml("正在检查更新...")
        QApplication.processEvents()
        check_error = ""
        try:
            updater = self.center.make_updater(url, secret or None)
            manifest = updater.check_update()
        except Exception as exc:  # noqa: BLE001
            updater = None
            manifest = None
            check_error = str(exc)
        finally:
            QApplication.restoreOverrideCursor()
        self._update_updater = updater
        self._update_manifest = manifest
        if check_error or updater is None:
            self.update_download_btn.setEnabled(False)
            self.update_result.setHtml(f"检查失败：{html.escape(check_error or '未知错误')}")
            return
        if manifest is None:
            self.update_download_btn.setEnabled(False)
            if updater.state.last_error_code == ErrorCode.UPDATER_OFFLINE:
                self.update_result.setHtml("没有发现更新，或更新源暂不可达。")
            else:
                self.update_result.setHtml("当前已是最新版本。")
            return
        self.update_download_btn.setEnabled(True)
        self.update_result.setHtml(
            f"<p><b>发现新版本：{html.escape(manifest.version)}</b></p>"
            f"<p>发布说明：<br>{html.escape(manifest.release_notes).replace(chr(10), '<br>')}</p>"
            f"<p>下载地址：<br>{html.escape(manifest.download_url)}</p>"
            f"<p>SHA256：<br>{html.escape(manifest.sha256)}</p>"
            f"<p>签名：<br>{html.escape(manifest.signature)}</p>"
        )

    def _on_update_download(self) -> None:
        manifest = self._update_manifest
        updater = self._update_updater
        if manifest is None or updater is None:
            QMessageBox.information(self, "提示", "请先检查更新。")
            return
        target, _ = QFileDialog.getSaveFileName(
            self,
            "保存已验证的更新包（不会自动替换正在运行的软件）",
            f"PerchLM_{manifest.version}.bin",
            "更新包 (*.bin *.exe);;所有文件 (*.*)",
        )
        if not target:
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        self.update_result.setHtml("正在下载并校验更新包...")
        QApplication.processEvents()
        try:
            result = updater.download_verify_and_apply(manifest, Path(target))
        except Exception as exc:  # noqa: BLE001
            result = {"ok": False, "error": str(exc)}
        finally:
            QApplication.restoreOverrideCursor()
        if result.get("ok"):
            self.update_result.setHtml(f"更新包已下载并通过 SHA256/签名校验：<br>{html.escape(target)}<br><br>请手动用该更新包替换程序（或等待后续独立安装器）。")
        else:
            self.update_result.setHtml(f"更新包下载/校验失败：<br>{html.escape(str(result.get('error', '未知错误')))}")
