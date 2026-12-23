"""页面 3：内置流式对话、多模态图片上传、场景提示词与双模型并排对比。"""

from __future__ import annotations

import datetime as dt
import html
import json
import re
import os
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.request import Request, urlopen

from PySide6.QtCore import QEvent, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QTextBrowser,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from perchlm.core.chat import (
    BUILTIN_PROMPT_TEMPLATES,
    LEGACY_GENERAL_PROMPT,
    ChatMessage,
    ChatSession,
    SamplingParams,
    extract_inference_metrics,
    format_inference_metrics,
    split_think_tags,
)
from perchlm.core.classifier import (
    TIER_CONFIG,
    ClassifierStats,
    EvalReport,
    RoutingDecision,
    UserFewShotStore,
    apply_action_template,
    build_thought_messages,
    classify_message,
    is_reasoning_model,
    parse_model_tier,
    run_offline_eval,
)
from perchlm.core.attachments import read_pdf_attachment, read_text_attachment
from perchlm.core.config import DEFAULT_APP_HOME, AppConfig
from perchlm.core.conversation_state import (
    LongTermMemoryStore,
    RequestScope,
    build_request_scope,
)
from perchlm.core.document_files import generate_document
from perchlm.core.extension_center import ExtensionCenter
from perchlm.core.response_contract import (
    extract_deliverable_text,
    looks_like_invalid_final,
    validate_final_answer,
)
from perchlm.core.hardware import HardwareProfile, HardwareRecommendationEngine
from perchlm.core.inference import looks_like_vision_model, vision_support_status
from perchlm.core.local_team import (
    SIMPLE_ROLE_PRESETS,
    LocalSubagentServer,
    clean_agent_search_query,
    plan_agent_search,
)
from perchlm.core.search_plan import (
    SearchPlan,
    ai_product_context,
    filter_search_results,
    plan_search,
)
from perchlm.core.websearch import (
    WebSearchResult,
    answer_uses_search_results,
    attach_search_context,
    build_search_context,
    build_search_failure_context,
    build_search_query,
    enrich_search_results,
    normalize_search_query,
    search_web,
)
from perchlm.ui.layout_utils import SizedScrollArea, fit_dialog
from perchlm.ui.pages.chat_view_builders import ChatViewBuildersMixin
from perchlm.ui.pages.chat_message_rendering import ChatMessageRenderingMixin, generated_file_path, generated_file_paths


class _SseChatWorker(QThread):
    """SSE 流式对话线程：分离正式回答与思考过程。

    推理模型可能通过 delta.reasoning_content 返回思考，也可能把 <think>…</think>
    直接写进 content。两种都拆出来：token_sig 给正式回答，reasoning_sig 给思考过程。
    """

    token_sig = Signal(str)
    reasoning_sig = Signal(str)
    done_sig = Signal(str)
    error_sig = Signal(str)

    def __init__(self, endpoint_url: str, api_key: str, payload: dict) -> None:
        super().__init__()
        self.endpoint_url = endpoint_url
        self.api_key = api_key
        self.payload = payload
        self._stop = False
        self.metrics: Dict[str, Any] = {}
        self._metric_chunk: Dict[str, Any] = {}

    def request_stop(self) -> None:
        self._stop = True

    @staticmethod
    def _trailing_tag_prefix_len(text: str, tag: str) -> int:
        max_k = min(len(text), len(tag))
        for k in range(max_k, 0, -1):
            if tag.startswith(text[-k:]):
                return k
        return 0

    def run(self) -> None:
        answer_chunks: List[str] = []
        raw_content = ""
        emitted_reasoning = ""
        emitted_answer = ""
        started_at = time.monotonic()
        self._metric_chunk = {}
        try:
            body = json.dumps(self.payload).encode("utf-8")
            req = Request(
                self.endpoint_url,
                data=body,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {self.api_key}",
                },
                method="POST",
            )
            with urlopen(req, timeout=120) as resp:
                for raw_line in resp:
                    if self._stop:
                        break
                    line = raw_line.decode("utf-8", errors="ignore").strip()
                    if not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if data_str == "[DONE]":
                        break
                    try:
                        obj = json.loads(data_str)
                        timings = obj.get("timings")
                        if isinstance(timings, dict):
                            self._metric_chunk["timings"] = timings
                        usage = obj.get("usage")
                        if isinstance(usage, dict):
                            self._metric_chunk["usage"] = usage
                        delta = obj["choices"][0].get("delta", {})
                        reasoning_delta = delta.get("reasoning_content") or delta.get("reasoning") or ""
                        if isinstance(reasoning_delta, str) and reasoning_delta:
                            self.reasoning_sig.emit(reasoning_delta)
                        content_delta = delta.get("content") or ""
                        if not isinstance(content_delta, str) or not content_delta:
                            continue
                        raw_content += content_delta
                        reasoning_text, answer_text = split_think_tags(raw_content)
                        if len(reasoning_text) > len(emitted_reasoning):
                            pending = reasoning_text[len(emitted_reasoning) :]
                            hold = self._trailing_tag_prefix_len(pending, "</think>")
                            if hold < len(pending):
                                emit = pending[:-hold] if hold else pending
                                if emit:
                                    self.reasoning_sig.emit(emit)
                                    emitted_reasoning += emit
                        if len(answer_text) > len(emitted_answer):
                            pending = answer_text[len(emitted_answer) :]
                            hold = self._trailing_tag_prefix_len(pending, "<think>")
                            if hold < len(pending):
                                emit = pending[:-hold] if hold else pending
                                if emit:
                                    answer_chunks.append(emit)
                                    emitted_answer += emit
                                    self.token_sig.emit(emit)
                    except Exception:
                        continue
            # 流结束时把暂存的标签前缀或尾部文本补发，避免吞字
            reasoning_text, answer_text = split_think_tags(raw_content)
            if len(reasoning_text) > len(emitted_reasoning):
                tail = reasoning_text[len(emitted_reasoning) :]
                if tail:
                    self.reasoning_sig.emit(tail)
                    emitted_reasoning += tail
            if len(answer_text) > len(emitted_answer):
                tail = answer_text[len(emitted_answer) :]
                if tail:
                    answer_chunks.append(tail)
                    emitted_answer += tail
                    self.token_sig.emit(tail)
            self.metrics = extract_inference_metrics(
                self._metric_chunk,
                time.monotonic() - started_at,
            )
            self.done_sig.emit("".join(answer_chunks))
        except Exception as exc:
            self.error_sig.emit(str(exc))


class _WebSearchWorker(QThread):
    """发送前联网搜索，避免阻塞界面。"""

    done_sig = Signal(str, object, str)

    def __init__(
        self,
        query: str,
        proxy_url: Optional[str],
        api_url: str = "",
        api_key: str = "",
        ttl_seconds: float = 1800.0,
        allowed_domains: Optional[List[str]] = None,
        blocked_domains: Optional[List[str]] = None,
    ) -> None:
        super().__init__()
        self.query = query
        self.proxy_url = proxy_url
        self.api_url = api_url
        self.api_key = api_key
        self.ttl_seconds = float(ttl_seconds or 0)
        self.allowed_domains = list(allowed_domains or [])
        self.blocked_domains = list(blocked_domains or [])

    def run(self) -> None:
        try:
            results = search_web(
                self.query,
                max_results=4,
                proxy=self.proxy_url,
                api_url=self.api_url,
                api_key=self.api_key,
                ttl_seconds=self.ttl_seconds,
                allowed_domains=self.allowed_domains,
                blocked_domains=self.blocked_domains,
            )
            self.done_sig.emit(self.query, list(results), "")
        except Exception as exc:  # noqa: BLE001
            self.done_sig.emit(self.query, [], str(exc))


class _ArenaSecondModelWorker(QThread):
    """双模型对比里自动启动右侧本地模型。"""

    ready_sig = Signal(str, str, object)
    error_sig = Signal(str)

    def __init__(self, config: AppConfig, model_path: str) -> None:
        super().__init__()
        self.config = config
        self.model_path = model_path

    def run(self) -> None:
        server = LocalSubagentServer(self.config, self.model_path)
        ok, error = server.start()
        if not ok:
            self.error_sig.emit(error or "右侧本地模型启动失败")
            return
        self.ready_sig.emit(server.endpoint_url, server.api_key, server)


class _SearchDecisionWorker(QThread):
    """文本分类调度：动态 few-shot + 本地模型 JSON + 程序侧置信分支。"""

    done_sig = Signal(object, str)

    def __init__(
        self,
        query: str,
        endpoint_url: str,
        api_key: str,
        model_name: str = "",
        strong_config: Optional[Dict[str, object]] = None,
    ) -> None:
        super().__init__()
        self.query = query
        self.endpoint_url = endpoint_url
        self.api_key = api_key
        self.model_name = model_name
        self.strong_config = strong_config

    def run(self) -> None:
        try:
            result, error = classify_message(
                self.query,
                self.endpoint_url,
                self.api_key,
                model_name=self.model_name,
                strong_config=self.strong_config,
            )
            self.done_sig.emit(result, error)
        except Exception as exc:  # noqa: BLE001
            self.done_sig.emit(None, str(exc))


class _EvalWorker(QThread):
    """后台运行 14 条离线评测集，避免阻塞界面。"""

    done_sig = Signal(object, str)

    def __init__(
        self,
        endpoint_url: str,
        api_key: str,
        model_name: str,
        strong_config: Optional[Dict[str, object]],
    ) -> None:
        super().__init__()
        self.endpoint_url = endpoint_url
        self.api_key = api_key
        self.model_name = model_name
        self.strong_config = strong_config

    def run(self) -> None:
        try:
            report = run_offline_eval(
                self.endpoint_url,
                self.api_key,
                model_name=self.model_name,
                strong_config=self.strong_config,
            )
            self.done_sig.emit(report, "")
        except Exception as exc:  # noqa: BLE001
            self.done_sig.emit(None, str(exc))


class ChatPage(ChatViewBuildersMixin, ChatMessageRenderingMixin, QWidget):
    """内置单模型对话 + 双模型并排对比竞技场。"""

    token_speed_sig = Signal(float)
    inference_metrics_sig = Signal(object)

    # 流式正文末尾的不可见定位符；用 QTextCursor 在它前面追加 token，
    # 避免每个 token 都 setHtml 重绘整页。
    _STREAM_MARKER = "\u2063" * 8

    def __init__(
        self,
        config: AppConfig,
        get_profile: Callable[[], Optional[HardwareProfile]],
        hw_engine: HardwareRecommendationEngine,
        parent: Optional[QWidget] = None,
        extension_center: Optional[ExtensionCenter] = None,
    ) -> None:
        super().__init__(parent)
        self.config = config
        self.get_profile = get_profile
        self.hw_engine = hw_engine
        self.extension_center = extension_center
        self.api_base_url = f"http://{config.default_host}:{config.default_port}/v1"
        self.api_key = config.api_key
        self.sessions: Dict[str, ChatSession] = {}
        self.current_session_id: Optional[str] = None
        self._sessions_file = DEFAULT_APP_HOME / "chat_sessions.json"
        self.pending_images: List[str] = []
        self.pending_documents: List[Dict[str, Any]] = []
        self._worker: Optional[_SseChatWorker] = None
        self._search_worker: Optional[_WebSearchWorker] = None
        self._decision_worker: Optional[_SearchDecisionWorker] = None
        self._pending_query = ""
        self._pending_search_query = ""
        self._pending_sources: List[WebSearchResult] = []
        self._pending_kb_hits: List[object] = []
        self._pending_route: Optional[RoutingDecision] = None
        self._pending_feedback_meta: Dict[str, object] = {}
        self._eval_worker: Optional[_EvalWorker] = None
        self._eval_dialog = None
        self._eval_result_lbl = None
        self._eval_btn = None
        self._thought_worker: Optional[_SseChatWorker] = None
        self._pending_answer_messages: Optional[List[dict]] = None
        self._request_in_flight = False
        self._request_token = 0
        self._retired_workers: List[QThread] = []
        self._request_session_id: Optional[str] = None
        self._request_endpoint_url = ""
        self._request_api_key = ""
        self._request_web_search = False
        self._web_search_attempted = False
        self._pending_search_plan: Optional[SearchPlan] = None
        self._request_kb = False
        self._request_deep_think = True
        self._request_model_name = ""
        self._request_model_is_reasoning = False
        self._cancel_after_thought = False
        self._generation_started_at = 0.0
        self._thinking_dots = 0
        self._tps_chunks = 0
        self._tps_window_start = time.monotonic()
        self._reasoning_collapsed: set = set()
        self._reasoning_expanded: set = set()
        self._run_details_expanded: set = set()
        self.advanced_mode = bool(getattr(config, "advanced_mode", False))
        self._mode_syncing = False
        self._thinking_timer = QTimer(self)
        self._thinking_timer.setInterval(500)
        self._thinking_timer.timeout.connect(self._on_thinking_tick)
        self._stream_rendered_len = -1
        self._arena_left_worker: Optional[_SseChatWorker] = None
        self._arena_right_worker: Optional[_SseChatWorker] = None
        self._arena_second_worker: Optional[_ArenaSecondModelWorker] = None
        self._arena_second_server: Optional[LocalSubagentServer] = None
        self._arena_search_worker: Optional[_WebSearchWorker] = None
        self._arena_left_endpoint = ""
        self._arena_right_endpoint = ""
        self._arena_left_key = ""
        self._arena_right_key = ""
        self._arena_pending_query = ""
        self._arena_search_plan = None
        self._arena_remaining = 0
        self._arena_choices_initialized = False
        self._arena_source_urls: list[str] = []
        self._collab_worker = None
        self._collab_placeholder: Optional[ChatMessage] = None
        self._collab_trace: list[str] = []
        self._collab_sources: list = []
        self._collab_token = 0
        self._collab_choices_initialized = False
        self._pending_auto_file_kind = ""
        # 聊天区“粘底”自动跟随：默认跟随最新内容；用户往上翻时暂停，滚回底部、
        # 切换/打开会话或发送新消息时恢复。（_chat_scroll_programmatic 用来区分
        # 程序自己滚到底部和用户手动滚动。）
        self._chat_stick_bottom = True
        self._chat_scroll_programmatic = False
        self._chat_scroll_pending = False
        # 普通单模型聊天的结构化诊断事件（P1-8）；智能体路径由 _AgentWorker 记录。
        self._diag = None
        self._diag_started = 0.0
        self._diag_stop_reason = ""
        # 本轮要求/历史/长期记忆分层：每轮发送时生成只读快照，不把旧约束拼进新问题。
        self._long_term_memory = LongTermMemoryStore()
        self._request_scope: Optional[RequestScope] = None
        self._pending_export_scope: Optional[RequestScope] = None
        self._active_agent_collab = False
        self._active_agent_mode_label = "本地智能体"
        self._model_provider: Optional[Callable[[], List[tuple]]] = None
        self._model_switcher: Optional[Callable[[str], tuple]] = None
        self._active_model_path = ""
        self._suppress_model_signal = False
        self._ready_timer = QTimer(self)
        self._ready_timer.setInterval(500)
        self._ready_timer.timeout.connect(self._check_model_ready)
        self._ready_deadline = 0.0
        self._init_ui()
        self.inference_metrics_sig.connect(self._record_fit_from_metrics)
        self._load_sessions()
        if not self.sessions:
            self._create_new_session("默认对话")

    def set_api_endpoint(self, base_url: str, api_key: str) -> None:
        if base_url:
            self.api_base_url = base_url
            self.api_key = api_key
            self.endpoint_in.setText(base_url)
            self._start_ready_watch()

    def bind_model_switcher(
        self,
        get_models: Callable[[], List[tuple]],
        switch_model: Callable[[str], tuple],
    ) -> None:
        """由主窗口绑定：列出本地模型 / 切换到指定模型。"""
        self._model_provider = get_models
        self._model_switcher = switch_model
        self.refresh_model_list()

    def refresh_model_list(self) -> None:
        if self._model_provider is None:
            return
        try:
            models = self._model_provider() or []
        except Exception:
            return
        self._suppress_model_signal = True
        self.model_cb.clear()
        for label, path in models:
            full_label = str(label)
            parts = full_label.split(" · ")
            short_label = " · ".join(parts[:2]) if len(parts) >= 2 else full_label
            self.model_cb.addItem(short_label, path)
            self.model_cb.setItemData(self.model_cb.count() - 1, full_label, Qt.ItemDataRole.ToolTipRole)
        # 默认选中：当前激活模型 → 上次使用的模型 → 库里第一个可用模型（都不触发自动启动）
        preferred = [p for p in (
            self._active_model_path,
            getattr(getattr(self, "config", None), "last_model_path", "") or "",
        ) if p]
        idx = -1
        for path in preferred:
            idx = self.model_cb.findData(path)
            if idx >= 0:
                break
        if idx < 0 and self.model_cb.count() > 0:
            idx = 0
        self.model_cb.setCurrentIndex(idx)
        self._suppress_model_signal = False
        self._refresh_arena_right_choices()
        self._refresh_collab_model_choices()
        self._sync_kit_composer()
        self._sync_model_chip()
        self._refresh_model_status_text()

    def _refresh_model_status_text(self) -> None:
        """顶栏状态：无模型 / 已选未连接 / 已连接模型名。"""
        label = getattr(self, "chat_status_lbl", None)
        if label is None:
            return
        if self._active_model_path:
            name = Path(self._active_model_path).stem
            label.setText(f"已连接 · {name}")
            return
        if self.model_cb.count() == 0:
            label.setText("还没有本地模型 · 去模型市场下载")
            return
        current = str(self.model_cb.currentText() or "").strip()
        label.setText(f"未连接 · 已选 {current.split(' · ')[0]}" if current else "尚未连接模型")

    def set_nav_callback(self, callback: Callable[[int], None]) -> None:
        """主窗口注入导航回调（空模型时引导去模型市场）。"""
        self._nav_callback = callback

    def _goto_market(self) -> None:
        callback = getattr(self, "_nav_callback", None)
        if callable(callback):
            callback(0)

    def set_active_model_path(self, file_path: str) -> None:
        self._active_model_path = file_path or ""
        if not self._active_model_path:
            self._ready_timer.stop()
            self.model_status_lbl.setText("")
            if not self._is_busy():
                self.send_btn.setEnabled(True)
        else:
            # 记住这次选中的模型，重启后模型选择器恢复到它
            try:
                if str(getattr(self.config, "last_model_path", "") or "") != self._active_model_path:
                    self.config.last_model_path = self._active_model_path
                    self.config.save()
            except Exception:
                pass
        self._suppress_model_signal = True
        idx = self.model_cb.findData(self._active_model_path) if self._active_model_path else -1
        self.model_cb.setCurrentIndex(idx)
        self._suppress_model_signal = False
        self._sync_model_chip()
        self._sync_kit_composer()
        self._refresh_model_status_text()
        self._refresh_upload_menu()
        self._update_attachment_status()
        if hasattr(self, "arena_right_model_cb"):
            self._refresh_arena_right_choices()
        if hasattr(self, "collab_model_cb"):
            self._refresh_collab_model_choices()

    def _on_model_selected(self, idx: int) -> None:
        if self._suppress_model_signal:
            return
        path = self.model_cb.itemData(idx)
        if not path or path == self._active_model_path:
            return
        if self._is_busy():
            QMessageBox.information(self, "正在处理", "请等待当前回答结束或先停止生成，再切换模型。")
            self.set_active_model_path(self._active_model_path)
            return
        if self._model_switcher is None:
            return
        self.model_status_lbl.setText("正在切换模型...")
        try:
            ok, msg = self._model_switcher(path)
        except Exception as exc:  # noqa: BLE001
            ok, msg = False, str(exc)
        if not ok:
            self.model_status_lbl.setText("")
            self.set_active_model_path(self._active_model_path)
            QMessageBox.warning(self, "切换模型失败", msg or "未知错误")
            return
        # 记住选择：重启后模型选择器恢复到它
        try:
            self.config.last_model_path = str(path)
            self.config.save()
        except Exception:
            pass
        self._sync_kit_composer()
        self.chat_status_lbl.setText(f"模型加载中 · {Path(str(path)).stem}")

    def _start_ready_watch(self) -> None:
        self._ready_deadline = time.monotonic() + 120.0
        self.model_status_lbl.setText("模型加载中，请稍候...")
        self.chat_status_lbl.setText(
            f"模型加载中 · {Path(self._active_model_path).stem}" if self._active_model_path else "模型加载中…"
        )
        if not self._is_busy():
            self.send_btn.setEnabled(False)
        if not self._ready_timer.isActive():
            self._ready_timer.start()
        self._check_model_ready()

    def _check_model_ready(self) -> None:
        if time.monotonic() > self._ready_deadline:
            self._ready_timer.stop()
            self.model_status_lbl.setText("模型加载超时，请查看本地模型库日志")
            self.chat_status_lbl.setText("模型加载超时 · 看本地模型库日志")
            if not self._is_busy():
                self.send_btn.setEnabled(True)
            return
        base = self.endpoint_in.text().strip().rstrip("/")
        if not base:
            return
        try:
            # llama-server 端口会先打开，但模型加载完成前 /v1/models 返回 503
            req = Request(f"{base}/models", headers={"Authorization": f"Bearer {self.api_key}"})
            with urlopen(req, timeout=1.5) as resp:
                if getattr(resp, "status", 200) != 200:
                    return
        except Exception:
            return
        self._ready_timer.stop()
        self.model_status_lbl.setText("模型已就绪，可以对话")
        if self._active_model_path:
            self.chat_status_lbl.setText(f"已连接 · {Path(self._active_model_path).stem}")
        if not self._is_busy():
            self.send_btn.setEnabled(True)
        self._record_active_measurement()

    def _record_fit_from_metrics(self, metrics: object) -> None:
        if isinstance(metrics, dict):
            self._record_active_measurement(metrics)

    def _record_active_measurement(self, metrics: Optional[Dict[str, Any]] = None) -> None:
        """模型加载/推理后回写 llama.cpp 实际内存与速度；失败静默，不改变任何加载策略。"""
        try:
            from perchlm.core.config import DEFAULT_APP_HOME
            from perchlm.core.hardware import record_llama_measurement
            profile = self.get_profile() if callable(getattr(self, "get_profile", None)) else None
            model_path = str(getattr(self, "_active_model_path", "") or self.model_cb.currentData() or "")
            if not profile or not model_path:
                return
            tps = None
            if isinstance(metrics, dict):
                try:
                    value = float(metrics.get("tokens_per_second") or 0.0)
                    tps = value if value > 0 else None
                except Exception:
                    tps = None
            context = int(getattr(self.config, "runtime_context_size", 0) or 0) or 4096
            offload_layers = int(getattr(self.config, "runtime_gpu_layers", -1))
            offload_backend = str(getattr(self.config, "runtime_offload_backend", "") or "")
            offload_total = int(getattr(self.config, "runtime_gpu_layers_total", 0) or 0)
            record_llama_measurement(
                profile, model_path=model_path, context_tokens=context,
                log_path=DEFAULT_APP_HOME / "logs" / "llama-server-last.log",
                tokens_per_second=tps,
                offload_layers=offload_layers, offload_backend=offload_backend,
                total_layers=offload_total,
            )
        except Exception:
            pass

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self.refresh_model_list()
        self._refresh_scope_banner()
        # 每次打开对话页都直接停在最新一条消息（粘底并恢复自动跟随）。
        self._scroll_chat_to_latest()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        # 选项区高度按内容申请；窗口宽度变化导致提示文字换行时重新申请高度。
        scroll = getattr(self, "_options_scroll", None)
        if scroll is not None:
            scroll.updateGeometry()
        self._apply_narrow_layout()

    def _apply_narrow_layout(self) -> None:
        """窄窗口自适应：高级抽屉打开时收起会话栏，并隐藏输入卡片的按键提示。

        根因：会话栏 224 + 对话区最小内容宽 + 抽屉 312 在 1280 逻辑宽下放不开，
        splitter 会把抽屉顶出窗口右缘（表现为右侧被裁 + 底部出现横向滚动条）。
        """
        width = int(self.width() or 0)
        narrow = 0 < width < 1400
        drawer_open = bool(getattr(self, "advanced_mode", False))
        left_panel = getattr(self, "left_panel", None)
        if left_panel is not None:
            hide_sessions = narrow and drawer_open
            left_panel.setVisible(not hide_sessions)
            # 隐藏时同时把最大宽度压到 0，QSplitter 的最小尺寸才不会再算上 224px
            if hide_sessions:
                left_panel.setMaximumWidth(0)
            else:
                left_panel.setFixedWidth(224)
        # 抽屉关闭时同样把宽度让出来，避免「最小宽度」把页面撑出横向滚动条
        drawer = getattr(self, "kit_drawer", None)
        if drawer is not None:
            if drawer_open:
                drawer.setFixedWidth(312)
            else:
                drawer.setMaximumWidth(0)
        # 输入卡片里的「回车发送 · Shift+回车换行」在窄窗口下让位给模型芯片
        composer = getattr(self, "kit_composer", None)
        if composer is not None:
            for child in composer.findChildren(QLabel):
                if "回车发送" in child.text():
                    child.setVisible(not narrow)
            # 窄窗口把「模式」芯片收起来（模式仍可在高级抽屉/旧下拉里改），给模型芯片留位置
            mode_chip = getattr(composer, "mode_chip", None)
            if mode_chip is not None:
                mode_chip.setVisible(not narrow)
        self._sync_kit_composer()
        # 窄窗口下页眉的硬件胶囊会撑高最小宽度（长文案不换行），让位给抽屉与对话区
        pill = getattr(self, "hw_pill", None)
        if pill is not None:
            pill.setVisible(not narrow)
    def _init_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        root.setSpacing(14)

        # 页眉：Kit 组件（标题 + 硬件 Pill + 分段控件 + 高级模式）
        from perchlm.ui.components import (
            HardwarePill, SegmentedControl, btn as kit_btn, hbox, label as kit_label, vbox,
        )

        head = hbox(spacing=10)
        head_col = vbox(spacing=1)
        head_col.addWidget(kit_label("对话", "PageTitle"))
        self.chat_status_lbl = kit_label("尚未连接模型", "Muted")
        head_col.addWidget(self.chat_status_lbl)
        head.addLayout(head_col, 1)
        self.hw_pill = HardwarePill()
        self.hw_pill.set_text("正在检测硬件…")
        head.addWidget(self.hw_pill, alignment=Qt.AlignmentFlag.AlignTop)
        self.model_seg = SegmentedControl(["单模型", "双模型"])
        self.model_seg.changed.connect(lambda index: self._switch_mode(index))
        head.addWidget(self.model_seg, alignment=Qt.AlignmentFlag.AlignTop)
        self.adv_btn = kit_btn("高级模式")
        self.adv_btn.setCheckable(True)
        self.adv_btn.setChecked(bool(getattr(self.config, "advanced_mode", False)))
        self.adv_btn.toggled.connect(self._on_kit_advanced_toggled)
        head.addWidget(self.adv_btn, alignment=Qt.AlignmentFlag.AlignTop)
        root.addLayout(head)

        # 接口地址：只在高级模式显示
        self.endpoint_label = kit_label("当前接口", "Faint")
        self.endpoint_in = QLineEdit(self.api_base_url)
        self.endpoint_in.setPlaceholderText("OpenAI 兼容接口，如 http://127.0.0.1:11435/v1")
        endpoint_row = QHBoxLayout()
        endpoint_row.setSpacing(8)
        endpoint_row.addWidget(self.endpoint_label)
        endpoint_row.addWidget(self.endpoint_in, 1)
        endpoint_host = QWidget()
        endpoint_host.setLayout(endpoint_row)
        endpoint_row.setContentsMargins(0, 0, 0, 0)
        self._endpoint_row_widget = endpoint_host
        # 顶部接口条是旧版残留；接口地址只在 Kit 抽屉里出现，这里永久隐藏（控件保留供代码引用）
        endpoint_host.hide()
        root.addWidget(endpoint_host)

        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_single_chat_view())
        self.stack.addWidget(self._build_arena_view())
        root.addWidget(self.stack, stretch=1)
        self._apply_chat_mode("daily")
        self.set_advanced_mode(bool(getattr(self.config, "advanced_mode", False)))

    def set_advanced_mode(self, enabled: bool) -> None:
        """默认简洁；高级模式恢复当前完整硬件/参数/原始日志信息。"""
        self.advanced_mode = bool(enabled)
        # 旧采样/模板面板已废弃：只当状态持有者，永远不显示（高级控件只保留 Kit 抽屉）
        legacy_panel = getattr(self, "right_panel", None)
        if legacy_panel is not None:
            legacy_panel.hide()
        if hasattr(self, "kit_drawer") and self.kit_drawer is not None:
            self.kit_drawer.setVisible(self.advanced_mode)
            if self.advanced_mode:
                # 抽屉刚显示时滚动区可能停在半行位置（顶部温度行被裁）：归零到最顶
                QTimer.singleShot(0, self._reset_drawer_scroll)
        for attr in (
            "scope_banner", "_advanced_opt_widget", "_advanced_collab_widget",
            "_advanced_file_widget", "_advanced_project_widget", "collab_hint", "auto_file_hint",
            "project_hint", "infer_metrics_lbl", "endpoint_label",
            "endpoint_in", "arena_manual_btn", "_endpoint_row_widget",
        ):
            widget = getattr(self, attr, None)
            if widget is not None:
                widget.setVisible(self.advanced_mode)
        if hasattr(self, "arena_manual_panel") and not self.advanced_mode:
            self.arena_manual_panel.setVisible(False)
        elif hasattr(self, "arena_manual_panel") and hasattr(self, "arena_manual_btn"):
            self.arena_manual_panel.setVisible(bool(self.arena_manual_btn.isChecked()))
        scroll = getattr(self, "_options_scroll", None)
        if scroll is not None:
            scroll.updateGeometry()
        self._apply_narrow_layout()
        self._render_chat()

    def _reset_drawer_scroll(self) -> None:
        drawer = getattr(self, "kit_drawer", None)
        if drawer is None:
            return
        try:
            from PySide6.QtWidgets import QScrollArea

            for area in drawer.findChildren(QScrollArea):
                area.ensureVisible(0, 0)
                area.verticalScrollBar().setValue(0)
            for spin in (getattr(drawer, "temperature", None), getattr(drawer, "top_p", None)):
                if spin is not None:
                    spin.clearFocus()
        except Exception:
            pass

    def _chat_mode_options(self) -> Dict[str, Any]:
        return {
            "web_search": bool(self.web_search_cb.isChecked()),
            "kb": bool(self.kb_cb.isChecked()),
            "deep_think": bool(self.deep_think_cb.isChecked()),
            "project": bool(self.project_cb.isChecked()),
            "auto_file": str(self.auto_file_cb.currentData() or ""),
            "collab": bool(self.collab_cb.isChecked()),
        }

    def _sync_mode_from_options(self) -> None:
        if getattr(self, "_mode_syncing", False):
            return
        from perchlm.core.chat_modes import mode_from_options
        mode = mode_from_options(self._chat_mode_options())
        idx = self.mode_cb.findData(mode)
        if idx >= 0:
            self._mode_syncing = True
            try:
                self.mode_cb.setCurrentIndex(idx)
            finally:
                self._mode_syncing = False

    def _on_mode_changed(self, _idx: int) -> None:
        if getattr(self, "_mode_syncing", False):
            return
        mode = str(self.mode_cb.currentData() or "custom")
        if mode == "custom":
            return
        self._apply_chat_mode(mode)

    # ------------------------------------------------ chip 交互（菜单仍驱动原有 combo）
    def _sync_mode_chip(self, _index: int = 0) -> None:
        chip = getattr(self, "mode_chip", None)
        if chip is not None:
            chip.setText(self.mode_cb.currentText() or "模式")

    def _rebuild_mode_menu(self) -> None:
        menu = getattr(self, "mode_menu", None)
        if menu is None:
            return
        menu.clear()
        for index in range(self.mode_cb.count()):
            action = menu.addAction(self.mode_cb.itemText(index))
            action.setCheckable(True)
            action.setChecked(index == self.mode_cb.currentIndex())
            action.triggered.connect(lambda _=False, i=index: self._pick_mode_index(i))

    def _pick_mode_index(self, index: int) -> None:
        self.mode_cb.setCurrentIndex(index)
        self._sync_mode_chip()

    def _sync_model_chip(self, _index: int = 0) -> None:
        chip = getattr(self, "model_chip", None)
        if chip is None:
            return
        label = str(self.model_cb.currentText() or "").strip()
        chip.setText(label.split(" · ")[0] if label else "选择模型")
        self._sync_kit_composer()

    def _rebuild_model_menu(self) -> None:
        menu = getattr(self, "model_menu", None)
        if menu is None:
            return
        menu.clear()
        if self.model_cb.count() == 0:
            action = menu.addAction("还没有本地模型，去模型市场下载")
            action.triggered.connect(self._goto_market)
            return
        for index in range(self.model_cb.count()):
            action = menu.addAction(self.model_cb.itemText(index))
            action.setCheckable(True)
            action.setChecked(index == self.model_cb.currentIndex())
            action.setToolTip(self.model_cb.itemData(index, Qt.ItemDataRole.ToolTipRole) or "")
            action.triggered.connect(lambda _=False, i=index: self.model_cb.setCurrentIndex(i))

    def _apply_chat_mode(self, mode: str) -> None:
        from perchlm.core.chat_modes import options_for_mode
        opts = options_for_mode(mode)
        if not opts:
            return
        self._mode_syncing = True
        try:
            self.web_search_cb.setChecked(bool(opts.get("web_search")))
            self.kb_cb.setChecked(bool(opts.get("kb")))
            self.deep_think_cb.setChecked(bool(opts.get("deep_think")))
            self.project_cb.setChecked(bool(opts.get("project")))
            self.collab_cb.setChecked(bool(opts.get("collab", False)))
            _want_auto = str(opts.get("auto_file") or "")
            for _i in range(self.auto_file_cb.count()):
                # findData("") 在 Qt 里会误匹配第 0 项（auto）；这里必须逐项按空串比对，
                # 否则会话里存的“只显示文字”会被还原成“自动识别”。
                if str(self.auto_file_cb.itemData(_i) or "") == _want_auto:
                    self.auto_file_cb.setCurrentIndex(_i)
                    break
            mode_idx = self.mode_cb.findData(mode)
            if mode_idx >= 0:
                self.mode_cb.setCurrentIndex(mode_idx)
        finally:
            self._mode_syncing = False

    def _switch_mode(self, idx: int) -> None:
        self.stack.setCurrentIndex(idx)
        if hasattr(self, "model_seg"):
            self.model_seg.set_index(idx, emit=False)
        if idx == 1:
            self._refresh_arena_right_choices()
        else:
            # 从“双模型并排对比”切回单对话，也停在最新消息。
            self._scroll_chat_to_latest()

    # ------------------------------------------------ Kit 组件接线
    _KIT_MODE_KEYS = {"日常问答": "daily", "联网查资料": "online", "生成文件": "files"}

    def _on_kit_send(self, text: str) -> None:
        """Kit Composer 的发送 → 走原有发送逻辑（阻塞时忽略）。"""
        if self._is_busy():
            return
        self.prompt_input.setPlainText(str(text or ""))
        self._on_send()
        try:
            self.kit_composer.input.clear()
        except Exception:
            pass

    def _on_kit_attach(self) -> None:
        """Kit 附件按钮 → 打开原有上传菜单（文本/代码/PDF/图片）。"""
        try:
            self._refresh_upload_menu()
            menu = getattr(self, "upload_menu", None)
            if menu is not None:
                button = getattr(self, "kit_composer", None)
                anchor = button.attach_btn if button is not None else self.upload_btn
                menu.exec(anchor.mapToGlobal(anchor.rect().bottomLeft()))
        except Exception:
            pass

    def _on_kit_mode(self, label: str) -> None:
        key = self._KIT_MODE_KEYS.get(str(label), "")
        if not key:
            return
        idx = self.mode_cb.findData(key)
        if idx >= 0:
            self.mode_cb.setCurrentIndex(idx)

    def _on_kit_model(self, label: str) -> None:
        if "去模型市场" in str(label):
            self._goto_market()
            return
        for index in range(self.model_cb.count()):
            if str(self.model_cb.itemText(index)).startswith(str(label)):
                self.model_cb.setCurrentIndex(index)
                return

    def _sync_kit_composer(self) -> None:
        """把真实模型列表、模式与忙碌状态同步到 Kit Composer。"""
        composer = getattr(self, "kit_composer", None)
        if composer is None:
            return
        try:
            labels = [self.model_cb.itemText(i) for i in range(self.model_cb.count())]
            current = self.model_cb.currentText()
            chip = composer.model_chip
            if labels:
                chip._options = labels
                chip._base = "模型"
                # 芯片上只显示模型名（下拉项仍带参数量），避免输入卡片被撑太宽
                display = str(current or labels[0]).split(" · ")[0]
                limit = 12 if 0 < int(self.width() or 0) < 1400 else 18
                if len(display) > limit:
                    display = display[: limit - 1] + "…"
                chip.set_value(display, emit=False)
            else:
                # 库为空：给出人话引导，点一下去模型市场（不是空下拉）
                chip._options = ["还没有本地模型，去模型市场下载"]
                chip._base = "模型"
                chip.set_value("还没有本地模型，去模型市场下载", emit=False)
        except Exception:
            pass

    # ------------------------------------------------ Kit 抽屉参数接线
    _KIT_SPIN_MAP = {
        "temperature": "temp_sb",
        "top_p": "top_p_sb",
        "top_k": "top_k_sb",
        "max_tokens": "max_tok_sb",
        "repeat_penalty": "rep_sb",
    }

    def _on_kit_param(self, key: str, value) -> None:
        """Kit 抽屉参数 → 现有控件/配置（不改后端语义）。"""
        try:
            attr = self._KIT_SPIN_MAP.get(str(key))
            if attr:
                widget = getattr(self, attr, None)
                if widget is not None:
                    widget.setValue(value)
                return
            if key == "system_prompt":
                self.sys_prompt_edit.setPlainText(str(value or ""))
            elif key == "dual_model":
                self.collab_cb.setChecked(bool(value))
            elif key == "sub_model":
                for index in range(self.collab_model_cb.count()):
                    if str(value).split("（")[0] in self.collab_model_cb.itemText(index):
                        self.collab_model_cb.setCurrentIndex(index)
                        break
            elif key == "file_output":
                # 抽屉文案「自动生成 Word/PPT/报告」= auto_file_cb 的 data "auto"（自动识别），
                # 「只显示文字」= data ""。旧实现用 index 1/0 映射，恰好把「自动」落到“只显示文字”。
                target = "auto" if "自动" in str(value) else ""
                # 逐项按 itemData 比较：findData("") 在 Qt 里会误匹配到第 0 项（auto）
                hit = -1
                for _i in range(self.auto_file_cb.count()):
                    if str(self.auto_file_cb.itemData(_i) or "") == target:
                        hit = _i
                        break
                if hit >= 0:
                    self.auto_file_cb.setCurrentIndex(hit)
                    # 同步写回当前会话的 UI 选项并保存，否则重开应用后还原成旧的“只显示文字”
                    self._apply_ui_to_session(self._get_session())
                    self.save_sessions()
            elif key == "exec_mode":
                mapping = {"自动（推荐）": 0, "自由执行": 1, "引导执行": 2}
                index = mapping.get(str(value))
                if index is not None:
                    self.execution_mode_cb.setCurrentIndex(index)
            elif key == "project_mode":
                self.project_cb.setChecked(bool(value))
        except Exception:
            pass

    def _sync_kit_drawer(self) -> None:
        """把当前会话的真实采样参数/系统提示词/接口填进 Kit 抽屉。"""
        drawer = getattr(self, "kit_drawer", None)
        if drawer is None:
            return
        session = self.sessions.get(self.current_session_id) if getattr(self, "sessions", None) else None
        try:
            params = getattr(session, "params", None)
            if params is not None:
                drawer.temperature.setValue(float(params.temperature))
                drawer.top_p.setValue(float(params.top_p))
                drawer.top_k.setValue(int(params.top_k))
                drawer.max_tokens.setValue(int(params.max_tokens))
                drawer.repeat.setValue(float(params.repeat_penalty))
            if session is not None:
                drawer.system_prompt.blockSignals(True)
                drawer.system_prompt.setPlainText(str(session.system_prompt or ""))
                drawer.system_prompt.blockSignals(False)
            drawer.endpoint.setText(self.endpoint_in.text().strip() or self.api_base_url)
            drawer.dual_switch.switch.blockSignals(True)
            drawer.dual_switch.switch.setChecked(bool(self.collab_cb.isChecked()))
            drawer.dual_switch.switch.blockSignals(False)
        except Exception:
            pass
        try:
            composer.mode_chip.set_value(self.mode_cb.currentText() or "日常问答", emit=False)
        except Exception:
            pass
        try:
            composer.set_busy(self._is_busy())
            composer.send_btn.setText("停止" if self._is_busy() else "发送")
        except Exception:
            pass

    def _on_kit_advanced_toggled(self, enabled: bool) -> None:
        self.config.advanced_mode = bool(enabled)
        try:
            self.config.save()
        except Exception:
            pass
        self.set_advanced_mode(bool(enabled))

    def set_hardware_summary(self, text: str, ok: bool = True) -> None:
        pill = getattr(self, "hw_pill", None)
        if pill is not None and text:
            try:
                pill.set_text(text)
            except Exception:
                pass

    def set_chat_status(self, text: str) -> None:
        label = getattr(self, "chat_status_lbl", None)
        if label is not None and text:
            label.setText(text)

    def _on_arena_manual_toggled(self, checked: bool) -> None:
        if hasattr(self, "arena_manual_panel"):
            self.arena_manual_panel.setVisible(bool(checked))

    def _refresh_arena_right_choices(self) -> None:
        if not hasattr(self, "arena_right_model_cb"):
            return
        current = self.arena_right_model_cb.currentData() or ""
        active = str(self._active_model_path or self.model_cb.currentData() or "")
        choices: List[Tuple[str, str]] = []
        if self._model_provider is not None:
            try:
                for label, path in self._model_provider() or []:
                    if not path or (active and str(path) == active):
                        continue
                    if looks_like_vision_model(Path(path)):
                        continue
                    choices.append((str(label), str(path)))
            except Exception:
                choices = []
        first_run = not self._arena_choices_initialized
        self.arena_right_model_cb.blockSignals(True)
        self.arena_right_model_cb.clear()
        self.arena_right_model_cb.addItem("不使用自动第二模型（手动接口）", "")
        for label, path in choices:
            self.arena_right_model_cb.addItem(f"{label}（本地）", path)
        idx = self.arena_right_model_cb.findData(current) if current else -1
        if idx < 0 and first_run and choices:
            idx = 1
        if idx < 0:
            idx = 0
        self.arena_right_model_cb.setCurrentIndex(idx)
        self.arena_right_model_cb.blockSignals(False)
        self._arena_choices_initialized = True
        if active:
            self.arena_left_model_lbl.setText(f"左侧模型：{Path(active).name}（当前对话模型）")
        else:
            self.arena_left_model_lbl.setText("左侧模型：请先在本地模型库启动一个模型")
        # Kit 双模型卡片头部：标题用真实模型名，meta 用「本地 · 当前对话模型 / 对比子模型」
        if hasattr(self, "arena_left_title_lbl"):
            self.arena_left_title_lbl.setText(Path(active).stem if active else "左侧模型（未启动）")
            self.arena_left_meta_lbl.setText("本地 · 当前对话模型")
        if hasattr(self, "arena_right_title_lbl"):
            right_path = str(self.arena_right_model_cb.currentData() or "")
            self.arena_right_title_lbl.setText(Path(right_path).stem if right_path else "右侧模型（手动接口）")
            self.arena_right_meta_lbl.setText("自动启动 · CPU 2048 上下文" if right_path else "手动接口")
        if not choices:
            self.arena_right_model_cb.setToolTip(
                "没有找到第二个本地文本 GGUF 模型；可用“高级：手动接口”连到已经启动的第二服务。"
            )
        else:
            self.arena_right_model_cb.setToolTip(self._dual_fit_tooltip(
                "选择用于并排对比的第二个本地模型。",
                active, str(self.arena_right_model_cb.currentData() or ""),
            ))

    def _on_collab_toggled(self, checked: bool) -> None:
        self.collab_model_cb.setEnabled(bool(checked))
        self.collab_role_cb.setEnabled(bool(checked))
        if checked:
            self._refresh_collab_model_choices()
            if not self.collab_model_cb.currentData():
                QMessageBox.information(
                    self,
                    "没有第二个本地模型",
                    "请先在模型市场下载另一个 GGUF 文本模型，或在本地模型库导入后，再开启双模型协作。",
                )
                self.collab_cb.setChecked(False)

                return
            self.collab_hint.setText("已开启：发送后主模型与子模型的交流显示在这条对话里")
            self.web_status_lbl.setText("双模型协作已开启：子模型会自动启动（CPU，2048 上下文）")
        else:
            self.collab_hint.setText("勾选后发送；子模型自动启动，两个模型的交流都显示在对话里")

    def _on_execution_mode_changed(self, _index: int) -> None:
        """保存执行路由偏好；下一次发送时生效，不中断当前任务。"""
        mode = str(self.execution_mode_cb.currentData() or "auto")
        self.config.agent_execution_mode = mode
        try:
            self.config.save()
        except Exception:
            pass

    def _refresh_collab_model_choices(self) -> None:
        if not hasattr(self, "collab_model_cb"):
            return
        current = self.collab_model_cb.currentData() or ""
        active = str(self._active_model_path or self.model_cb.currentData() or "")
        choices: List[Tuple[str, str]] = []
        if self._model_provider is not None:
            try:
                for label, path in self._model_provider() or []:
                    if not path or (active and str(path) == active):
                        continue
                    if looks_like_vision_model(Path(path)):
                        continue
                    choices.append((str(label), str(path)))
            except Exception:
                choices = []
        self.collab_model_cb.blockSignals(True)
        self.collab_model_cb.clear()
        self.collab_model_cb.addItem("先下载/导入另一个本地文本模型", "")
        for label, path in choices:
            self.collab_model_cb.addItem(f"{label}（本地）", path)
        idx = self.collab_model_cb.findData(current) if current else -1
        if idx < 0 and choices:
            idx = 1
        if idx < 0:
            idx = 0
        self.collab_model_cb.setCurrentIndex(idx)
        self.collab_model_cb.blockSignals(False)
        self._collab_choices_initialized = True
        self.collab_model_cb.setToolTip(
            self._dual_fit_tooltip(
                "选另一个本地 GGUF 文本模型；发送时会自动启动（CPU、2048 上下文），结束自动关闭。",
                active, str(self.collab_model_cb.currentData() or ""),
            ) if choices
            else "没有找到第二个本地文本模型；请先下载/导入另一个模型。"
        )

    def _dual_fit_tooltip(self, base: str, active: str, second: str) -> str:
        """双模型协作/并排共用合并判定，不各自判“推荐”。"""
        try:
            from perchlm.core.hardware import dual_model_fit, model_spec_from_path
            profile = self.get_profile() if callable(getattr(self, "get_profile", None)) else None
            if not profile or not active or not second:
                return base
            specs = [model_spec_from_path(active), model_spec_from_path(second)]
            if any((not w) or (not p) for w, p in specs):
                return base
            fit = dual_model_fit(profile, specs, context_tokens=4096)
            return (
                f"{base}\n双模型合并判定：{fit['label']}\n"
                f"估算合计 {fit['estimated_low_gb']}–{fit['estimated_high_gb']} GB / "
                f"总显存 {fit['total_vram_gb']:.1f} GB（仅提示，不拦截选择或启动）"
            )
        except Exception:
            return base

    def _remember_explicit_memory(self, text: str) -> None:
        """只有“记住/长期记住/以后都按这个”才会写入；普通对话不写长期记忆。"""
        try:
            item = self._long_term_memory.remember_explicit(text)
        except Exception as exc:  # noqa: BLE001
            self.web_status_lbl.setText(f"长期记忆写入失败：{exc}")
            return
        if item is not None:
            self.web_status_lbl.setText(f"已写入长期记忆：{str(item.get('text', ''))[:60]}")

    def _build_request_scope(self, text: str, session: Optional[ChatSession]) -> RequestScope:
        messages = list(session.messages) if session is not None else []
        try:
            return build_request_scope(text, messages, memory_store=self._long_term_memory)
        except Exception:
            return build_request_scope(text, [])

    @staticmethod
    def _with_scope_memories(messages: List[dict], scope: Optional[RequestScope]) -> List[dict]:
        """把本轮约束与显式长期记忆作为独立系统层注入，不写回用户历史消息。"""
        if scope is None:
            return messages
        notes: List[dict] = [{
            "role": "system",
            "content": "【本轮约束（只对本轮有效；不继承上一轮无关的字数/格式/主题要求）】" + scope.describe(),
        }]
        if scope.long_term_memories:
            memory_text = "；".join(str(m.get("text") or "") for m in scope.long_term_memories if m.get("text"))
            if memory_text:
                notes.append({
                    "role": "system",
                    "content": "【长期记忆（用户明确要求长期遵守；仅作背景，不覆盖本轮明确要求）】" + memory_text,
                })
        items = list(messages)
        if items and items[0].get("role") == "system":
            return [items[0]] + notes + items[1:]
        return notes + items

    def _refresh_scope_banner(self) -> None:
        """刷新对话页顶部常驻的本轮约束横幅（P0-1）。"""
        lbl = getattr(self, "scope_banner_lbl", None)
        if lbl is None:
            return
        scope = self._request_scope
        try:
            memory_count = len(self._long_term_memory.load())
        except Exception:
            memory_count = 0
        if scope is None:
            text = "本轮约束：尚未发送；新消息会重新解析主题 / 字数 / 格式 / 联网方式。"
        else:
            text = "本轮约束（下一条消息会重新解析）：" + scope.describe()
            if memory_count:
                text += f"；长期记忆库共 {memory_count} 条"
        lbl.setText(text)
        lbl.setToolTip(text)
        btn = getattr(self, "scope_memory_btn", None)
        if btn is not None:
            btn.setText(f"查看记忆（{memory_count}）")

    def _on_clear_turn_scope(self) -> None:
        """清除这一轮的约束快照；下一条消息仍会按新输入重新生成。"""
        self._request_scope = None
        self._pending_export_scope = None
        self._refresh_scope_banner()
        self.web_status_lbl.setText("已清除本轮约束快照；下一条消息会重新解析主题 / 字数 / 格式 / 联网。")

    def _open_long_term_memory_dialog(self) -> None:
        dlg = QDialog(self)
        dlg.setWindowTitle("长期记忆")
        fit_dialog(dlg, 640, 420)
        layout = QVBoxLayout(dlg)
        tip = QLabel(
            "只有你明确说“记住 / 长期记住 / 以后都按这个”才会写入长期记忆；"
            "每条都带作用域（全局/当前会话/当前项目），可选中删除。普通对话不会自动写入。"
        )
        tip.setWordWrap(True)
        layout.addWidget(tip)
        listw = QListWidget()
        layout.addWidget(listw, stretch=1)
        status = QLabel("")
        layout.addWidget(status)

        def refresh() -> None:
            listw.clear()
            items = self._long_term_memory.load()
            for item in items:
                scope_key = str(item.get("scope") or "global")
                scope_label = {"global": "全局", "session": "当前会话", "project": "当前项目"}.get(scope_key, scope_key)
                label = f"[{scope_label}] {item.get('text', '')}（{item.get('created_at', '')}）"
                listw.addItem(label)
                listw.item(listw.count() - 1).setData(Qt.ItemDataRole.UserRole, item.get("id"))
            if self._long_term_memory.last_error:
                status.setText(self._long_term_memory.last_error)
            elif not items:
                status.setText("暂无长期记忆。")
            else:
                status.setText(f"共 {len(items)} 条")

        def add_item() -> None:
            text, ok = QInputDialog.getText(dlg, "新增长期记忆", "内容：")
            if not ok or not text.strip():
                return
            try:
                self._long_term_memory.remember_explicit("记住：" + text.strip())
            except Exception as exc:  # noqa: BLE001
                status.setText(f"写入失败：{exc}")
            refresh()

        def delete_selected() -> None:
            current = listw.currentItem()
            if current is None:
                return
            mid = str(current.data(Qt.ItemDataRole.UserRole) or "")
            if not mid:
                return
            if QMessageBox.question(dlg, "删除长期记忆", "确定删除选中的这条长期记忆？") != QMessageBox.StandardButton.Yes:
                return
            try:
                self._long_term_memory.delete(mid)
            except Exception as exc:  # noqa: BLE001
                status.setText(f"删除失败：{exc}")
            refresh()

        def clear_all() -> None:
            items = self._long_term_memory.load()
            if not items:
                return
            if QMessageBox.question(dlg, "清空长期记忆", f"确定删除全部 {len(items)} 条长期记忆？") != QMessageBox.StandardButton.Yes:
                return
            for item in items:
                self._long_term_memory.delete(str(item.get("id") or ""))
            refresh()

        row = QHBoxLayout()
        add_btn = QPushButton("新增")
        add_btn.clicked.connect(add_item)
        del_btn = QPushButton("删除选中")
        del_btn.clicked.connect(delete_selected)
        clear_btn = QPushButton("清空全部")
        clear_btn.clicked.connect(clear_all)
        close_btn = QPushButton("关闭")
        close_btn.clicked.connect(dlg.accept)
        row.addWidget(add_btn)
        row.addWidget(del_btn)
        row.addWidget(clear_btn)
        row.addStretch()
        row.addWidget(close_btn)
        layout.addLayout(row)
        refresh()
        dlg.exec()
        self._refresh_scope_banner()

    def _on_send_collab(self) -> None:
        s = self._get_session()
        raw_text = self.prompt_input.toPlainText().strip()
        has_attachments = bool(self.pending_images or self.pending_documents)
        if not s or (not raw_text and not has_attachments):
            return
        if self.pending_images:
            QMessageBox.information(self, "智能体模式暂不支持图片", "双模型协作/本地项目模式先支持文字和文本/PDF 附件；请移除图片。")
            return
        if self._is_busy():
            return
        self._chat_stick_bottom = True
        use_collab = bool(self.collab_cb.isChecked())
        use_project = bool(self.project_cb.isChecked())
        submodel = str(self.collab_model_cb.currentData() or "") if use_collab else ""
        if use_collab and not submodel:
            QMessageBox.information(self, "还没有子模型", "请先在“子模型”里选择另一个本地文本模型；没有的话先去模型市场下载。")
            return
        workspace_dir = ""
        if use_project:
            raw_workspace = self.project_dir_in.text().strip()
            workspace = (
                Path(raw_workspace).expanduser()
                if raw_workspace
                else (DEFAULT_APP_HOME / "projects" / "local_workspace")
            )
            if workspace.exists() and not workspace.is_dir():
                QMessageBox.warning(self, "工作区不可用", "项目工作区必须是一个文件夹。")
                return
            try:
                workspace.mkdir(parents=True, exist_ok=True)
                workspace_dir = str(workspace.resolve())
            except Exception as exc:  # noqa: BLE001
                QMessageBox.warning(self, "工作区不可用", str(exc))
                return
            self.project_dir_in.setText(workspace_dir)
        endpoint = self.endpoint_in.text().strip().rstrip("/")
        if not endpoint:
            QMessageBox.information(self, "还没有主模型", "请先在本地模型库启动主模型。")
            return
        query_text = raw_text or "请阅读并分析上传的文件。"
        auto_kind = self._resolve_file_kind(str(self.auto_file_cb.currentData() or ""), query_text)
        self._pending_auto_file_kind = auto_kind
        self._update_attachment_status()
        # 本轮要求 / 历史 / 长期记忆显式分层：新问题不读取旧约束，只有明确追问才带历史。
        self._remember_explicit_memory(query_text)
        scope = self._build_request_scope(query_text, s)
        self._request_scope = scope
        self._pending_export_scope = scope
        self._refresh_scope_banner()
        document_context = self._format_pending_documents()
        message_content = query_text + ("\n\n" + document_context if document_context else "")
        use_previous_context = bool(scope.history_allowed)
        history_lines: List[str] = []
        if use_previous_context:
            for m in s.messages[-4:]:
                if m.role not in ("user", "assistant") or not (m.content or "").strip():
                    continue
                label = "用户" if m.role == "user" else "PerchLM"
                text = m.content.strip()
                if m.role == "assistant":
                    if text.startswith("🫧"):
                        continue
                    text = self._answer_body_for_export(text)
                if not text.strip():
                    continue
                if len(text) > 400:
                    # 智能体循环的上下文很紧：最近历史只留短摘要，避免 4096 上下文溢出。
                    text = text[:400] + "…"
                history_lines.append(f"{label}：{text}")
        # 搜索只取本轮主题/关键词；不把“不少于xx字/Word”等要求塞给搜索引擎。
        search_hint = scope.turn_constraints.topic or query_text
        current_request = scope.current_request
        goal = message_content
        if history_lines:
            goal = "【最近对话，仅供理解上下文】\n" + "\n".join(history_lines) + "\n\n【用户当前请求】\n" + message_content
        format_note = self._auto_file_format_note(auto_kind)
        if format_note:
            goal += "\n\n" + format_note
        if use_collab:
            goal += (
                "\n\n【协作要求】本轮必须实际调用 delegate_task，至少一次，让子模型参与；"
                "不要跳过子模型直接完成全部任务。"
            )
            if re.search(r"文章|作文|论文|综述", query_text or ""):
                goal += (
                    "\n【长文写作分工】子模型只负责查资料、列提纲或复核；"
                    "最终文章必须由主模型自己撰写。不要重复把同一个“写全文”任务交给子模型；"
                    "请直接利用已有搜索资料完成正文。"
                )
        if use_project:
            goal += (
                f"\n\n【本地项目模式】工作区：{workspace_dir}\n"
                "请使用 list_workspace / read_file / write_file / run_python_file / "
                "make_presentation / make_document 等工具真正创建或修改文件。"
                "用户要求做 PPT 或报告时，必须调用对应工具生成实际文件，不要只给步骤或文字。"
                "写代码时请真正写入 .py/.html/.css/.js 等项目文件，并尽量运行 Python 测试检查；"
                "写 Python 时不要用跨行的单引号 f-string（会 SyntaxError）；需要多行就用三引号或多次 print。"
                "run_python_file 返回 exit_code 非 0 时，必须先用 write_file 修改脚本再重新运行，"
                "不要原样重复调用同一个失败命令。"
                "工作区里可能已有用户正在用的旧文件（不要删除）：需要写同名文件可以直接覆盖"
                "（程序会自动备份旧文件），也可以先用 read_file 查看再改。"
                "完成后用 list_workspace 确认文件存在，并在最终回答中列出生成的文件路径。"
                "不要访问工作区以外的路径。"
            )
        mode_label = (
            "双模型协作 + 本地项目模式"
            if use_collab and use_project
            else ("双模型协作" if use_collab else "本地项目模式")
        )
        self._active_agent_collab = use_collab
        self._active_agent_mode_label = mode_label

        if self._collab_worker is not None:
            self._retired_workers.append(self._collab_worker)
            self._collab_worker = None
        self._prune_retired_workers()
        self._apply_ui_to_session(s)
        s.messages.append(ChatMessage(role="user", content=message_content))
        placeholder = ChatMessage(
            role="assistant",
            content=f"🫧 {mode_label}启动中：正在判断是否联网，并准备工具...",
        )
        s.messages.append(placeholder)
        self._collab_placeholder = placeholder
        self._collab_trace = [placeholder.content]
        self._collab_sources = []
        self._collab_token += 1
        token = self._collab_token
        self._request_token += 1
        self._request_session_id = self.current_session_id
        self._request_in_flight = True
        self._request_endpoint_url = endpoint + "/chat/completions"
        self._request_api_key = self.api_key
        self._request_web_search = bool(self.web_search_cb.isChecked())
        self._request_kb = bool(self.kb_cb.isChecked() and self.extension_center is not None)
        self._pending_sources = []
        self._pending_search_plan = None
        self._pending_route = None
        self._pending_feedback_meta = {}

        self.pending_images.clear()
        self.pending_documents.clear()
        self._update_attachment_status()
        self.prompt_input.clear()
        self.send_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self._thinking_timer.stop()
        self.web_status_lbl.setText(f"{mode_label}运行中：正在判断联网 / 准备工具...")
        self.infer_metrics_lbl.setText(f"{mode_label}：独立工具循环，未合并 token 统计")
        self._render_chat()
        self.save_sessions()

        from perchlm.ui.pages.extensions_page import _AgentWorker

        # 按当前模型的上下文能力给智能体算提示词 / 输出预算（P1-1）。
        prompt_budget = 0
        max_out = 0
        try:
            from perchlm.core.model_capabilities import detect_model_capabilities, resolve_agent_budget

            if self._active_model_path:
                _caps = detect_model_capabilities(self._active_model_path)
                # 本地模型库可能因显存/端口只启动了较小的 -c；以实际运行预算为准再取小，
                # 否则按模型标称 32k 生成提示词会在小上下文服务上 HTTP 400。
                _budget = resolve_agent_budget(
                    _caps,
                    runtime_context_size=int(getattr(self.config, "runtime_context_size", 0) or 0),
                    runtime_prompt_budget=int(getattr(self.config, "runtime_prompt_budget", 0) or 0),
                    runtime_max_output_tokens=int(getattr(self.config, "runtime_max_output_tokens", 0) or 0),
                )
                prompt_budget, max_out = int(_budget.prompt_chars), int(_budget.max_tokens)
        except Exception:
            prompt_budget, max_out = 0, 0

        worker = _AgentWorker(
            self.extension_center,
            endpoint,
            self.api_key,
            goal,
            6,
            app_config=self.config,
            simple_subagent_model=submodel,
            simple_role=str(self.collab_role_cb.currentData() or "assistant"),
            web_search_enabled=bool(self.web_search_cb.isChecked()),
            workspace_dir=workspace_dir,
            search_query=search_hint,
            current_request=current_request,
            request_scope=scope,
            prompt_char_budget=prompt_budget,
            max_output_tokens=max_out,
            model_path=self._active_model_path,
        )
        self.web_status_lbl.setText(f"{mode_label}运行中：{scope.describe()[:160]}")
        self.web_status_lbl.setToolTip(scope.describe())
        self._collab_worker = worker
        worker.search_sig.connect(lambda result, t=token: self._on_collab_search(t, result))
        worker.tools_sig.connect(lambda names, t=token: self._on_collab_tools(t, names))
        worker.step_sig.connect(lambda trace, t=token: self._on_collab_step(t, trace))
        worker.subagent_sig.connect(lambda event, t=token: self._on_collab_subagent(t, event))
        worker.done_sig.connect(lambda result, t=token: self._on_collab_done(t, result))
        worker.error_sig.connect(lambda error, t=token: self._on_collab_error(t, error))
        worker.start()

    def _collab_append(self, token: int, text: str) -> None:
        if token != self._collab_token or self._collab_placeholder is None:
            return
        self._collab_trace.append(text)
        self._collab_placeholder.content = "\n".join(self._collab_trace).strip() + "\n"
        if self.current_session_id == self._request_session_id:
            self._render_chat()

    def _on_collab_search(self, token: int, result: object) -> None:
        if not isinstance(result, dict):
            return
        if result.get("skipped"):
            self._collab_append(token, "🔎 检索判断：本地任务/问候，本轮跳过联网。")
            return
        query = str(result.get("query") or "")
        if result.get("error"):
            self._collab_append(token, f"🔎 联网搜索（{query}）失败：{result.get('error')}")
            return
        results = list(result.get("results") or [])
        self._collab_sources = results
        lines = [f"🔎 联网搜索：{query}（{len(results)} 条结果）"]
        for i, item in enumerate(results[:5], 1):
            title = str(getattr(item, "title", "") or "")
            url = str(getattr(item, "url", "") or "")
            lines.append(f"[{i}] {title} | {url}")
        self._collab_append(token, "\n".join(lines))

    def _on_collab_tools(self, token: int, names: object) -> None:
        tool_names = [str(name) for name in (names or [])]
        self._collab_append(token, "🧰 可用工具：" + ("、".join(tool_names) if tool_names else "无"))

    def _on_collab_step(self, token: int, trace: object) -> None:
        step_index = int(getattr(trace, "step_index", 0) or 0)
        duration = float(getattr(trace, "duration_ms", 0.0) or 0.0)
        thought = str(getattr(trace, "thought", "") or "").strip()
        tool_name = getattr(trace, "tool_name", None)
        tool_args = getattr(trace, "tool_args", None)
        observation = str(getattr(trace, "observation", "") or "").strip()
        ok = bool(getattr(trace, "ok", True))
        lines = [f"── 主模型 · 第 {step_index} 步（{duration / 1000.0:.1f} 秒）──"]
        if thought:
            lines.append(f"思考：{thought}")
        if tool_name:
            lines.append(f"调用工具：{tool_name}")
            if tool_args:
                try:
                    lines.append("参数：" + json.dumps(tool_args, ensure_ascii=False))
                except Exception:
                    lines.append("参数：" + str(tool_args))
            if len(observation) > 1200:
                observation = observation[:1200] + "…"
            lines.append(("观察：" if ok else "工具失败：") + (observation or "（空）"))
        else:
            lines.append("未调用工具，直接回答。")
        self._collab_append(token, "\n".join(lines))

    def _on_collab_subagent(self, token: int, event: object) -> None:
        if not isinstance(event, dict):
            return
        kind = str(event.get("type") or "")
        name = str(event.get("agent_name") or event.get("agent_id") or "子模型")
        if kind == "notice":
            self._collab_append(token, "⚙ " + str(event.get("text") or ""))
            return
        if kind == "started":
            task = str(event.get("task") or "")
            self._collab_append(token, f"📨 主模型 → {name}：{task}")
            return
        if kind == "step":
            step = event.get("step")
            idx = int(getattr(step, "step_index", 0) or 0)
            duration = float(getattr(step, "duration_ms", 0.0) or 0.0)
            thought = str(getattr(step, "thought", "") or "").strip()
            tool_name = getattr(step, "tool_name", None)
            observation = str(getattr(step, "observation", "") or "").strip()
            lines = [f"  ↳ {name} · 第 {idx} 步（{duration / 1000.0:.1f} 秒）"]
            if thought:
                lines.append(f"    思考：{thought}")
            if tool_name:
                lines.append(f"    调用工具：{tool_name}")
                if len(observation) > 900:
                    observation = observation[:900] + "…"
                lines.append("    " + ("观察：" if bool(getattr(step, "ok", True)) else "工具失败：") + (observation or "（空）"))
            else:
                lines.append("    未调用工具，直接给出子模型回答。")
            self._collab_append(token, "\n".join(lines))
            return
        if kind == "finished":
            ok = bool(event.get("ok"))
            duration = float(event.get("duration_ms", 0.0) or 0.0)
            body = str(event.get("result") or event.get("error") or "").strip()
            if len(body) > 1200:
                body = body[:1200] + "…"
            icon = "📬" if ok else "⚠️"
            self._collab_append(
                token,
                f"{icon} {name} → 主模型（{'成功' if ok else '失败'}，{duration / 1000.0:.1f} 秒）：\n{body or '（空）'}",
            )

    def _on_collab_done(self, token: int, result: object) -> None:
        if (
            token != self._collab_token
            or self._collab_placeholder is None
            or not self._request_in_flight
        ):
            return
        sid = self._request_session_id
        final_answer = str(getattr(result, "final_answer", "") or "").strip()
        reason = str(getattr(result, "stopped_reason", "") or "completed")
        # 已提交到工作区的真实产物 → 统一用【已生成文件】标记带回 UI（与长文阶段机同一通路）。
        # 长文标记里如果是暂存路径，按文件名替换为正式工作区的已提交路径。
        try:
            committed = [str(p) for p in (getattr(result, "committed_files", None) or [])]
            if committed and reason == "completed":
                from perchlm.ui.pages.chat_message_rendering import attach_committed_files

                final_answer = attach_committed_files(final_answer, committed)
        except Exception:
            pass
        self._collab_append(token, "══════ 最终回答（主模型）══════\n" + (final_answer or "（空）") + f"\n结束原因：{reason}")
        placeholder = self._collab_placeholder
        placeholder.sources = [
            {
                "title": str(getattr(item, "title", "") or ""),
                "url": str(getattr(item, "url", "") or ""),
                "snippet": str(getattr(item, "snippet", "") or ""),
            }
            for item in self._collab_sources
        ]
        delegated = 0
        try:
            delegated = int(self._collab_worker.loop.subagent_manager.delegation_count)
        except Exception:
            delegated = 0
        if self._active_agent_collab and delegated <= 0:
            placeholder.warning = (
                "这轮主模型没有实际调用子模型（本轮只运行了主模型自己的工具链）。"
                "可以重试，并在目标里写清楚“先让子模型查/复核，再回答”；若仍不委派，请换更强的模型。"
            )
        if reason == "error":
            placeholder.warning = (
                "本轮智能体模型调用失败（常见原因：上下文过长 / HTTP 400）。"
                "程序已自动压缩上下文重试；仍未恢复。未把错误信息自动生成为文件，请重试或缩短问题。"
            )
        elif reason == "fallback":
            placeholder.warning = (
                "工具循环没有正常收尾，程序用预搜索资料直接整理了一份回答（标记 fallback，任务未确认完成）。"
                "本轮未自动生成文件；请检查工作区里的文件是否真的齐全、脚本是否真的跑通，或重试。"
            )
        elif reason == "incomplete":
            detail = str(getattr(result, "deliverable_detail", "") or "要求的文件/脚本未完成")
            placeholder.warning = (
                "工作区交付检查未通过：" + detail + "。"
                "任务未确认完成（标记 incomplete）；请查看工作区文件后重试，或让智能体继续补做。"
            )
        elif reason != "completed":
            placeholder.warning = (
                f"本轮智能体没有正常完成（{reason}），未自动生成文件。"
                "请重试，或把问题拆小/减少同时勾选的模式。"
            )
        elif self._looks_like_agent_failure(final_answer):
            placeholder.warning = (
                "本轮最终回答是无效的 JSON/工具调用文本，未自动生成文件。"
                "请重试；如果反复出现，请换更强的主模型或减少同时勾选的模式。"
            )
        auto_kind = self._pending_auto_file_kind
        self._pending_auto_file_kind = ""
        export_msg = ChatMessage(role="assistant", content=final_answer, sources=list(placeholder.sources))
        self._collab_placeholder = None
        # 保留 worker 引用：done_sig 在 run() 返回前发出，立即丢掉引用可能导致
        # QThread 在仍运行时被销毁而崩溃；下一次发送前会转入 _retired_workers。
        self._finish_without_answer()
        if self.current_session_id == sid:
            self._render_chat()
        strategy = str(getattr(result, "execution_strategy", "") or "")
        strategy_label = {
            "guided": "引导式",
            "free": "自由循环",
            "longform": "长文阶段机",
        }.get(strategy, "")
        strategy_note = f"，{strategy_label}" if strategy_label else ""
        if self._active_agent_collab:
            self.web_status_lbl.setText(
                f"{self._active_agent_mode_label}结束（{reason}{strategy_note}，主模型实际委派 {delegated} 次）"
            )
        else:
            self.web_status_lbl.setText(f"{self._active_agent_mode_label}结束（{reason}{strategy_note}）")
        self.save_sessions()
        export_scope = self._pending_export_scope or self._request_scope
        # 项目模式的长文已由阶段机直接落盘到工作区，不再往 exports 重复生成一份。
        delivered_in_workspace = "【已生成文件】" in final_answer and bool(
            str(getattr(self._collab_worker, "workspace_dir", "") or "").strip()
        )
        if (
            auto_kind
            and final_answer
            and reason == "completed"
            and not delivered_in_workspace
            and not self._looks_like_agent_failure(final_answer)
        ):
            self._auto_export_message(export_msg, auto_kind, scope=export_scope)
        self._pending_export_scope = None

    def _on_collab_error(self, token: int, error: str) -> None:
        if token != self._collab_token or self._collab_placeholder is None or not self._request_in_flight:
            return
        self._pending_auto_file_kind = ""
        self._pending_export_scope = None
        sid = self._request_session_id
        self._collab_append(token, f"❌ {self._active_agent_mode_label}失败：" + str(error or "未知错误"))
        placeholder = self._collab_placeholder
        placeholder.warning = f"本轮{self._active_agent_mode_label}没有正常完成。"
        self._collab_placeholder = None
        self._finish_without_answer()
        if self.current_session_id == sid:
            self._render_chat()
        self.web_status_lbl.setText(f"{self._active_agent_mode_label}失败，详情见对话")
        self.save_sessions()

    def _new_session_id(self) -> str:
        n = len(self.sessions) + 1
        while f"sess_{n}" in self.sessions:
            n += 1
        return f"sess_{n}"

    def _sessions_payload(self) -> Dict[str, Any]:
        return {
            "version": 1,
            "current": self.current_session_id or "",
            "sessions": [
                {
                    "session_id": s.session_id,
                    "title": s.title,
                    "system_prompt": s.system_prompt,
                    "params": asdict(s.params),
                    "messages": [asdict(m) for m in s.messages],
                }
                for s in self.sessions.values()
            ],
        }

    def save_sessions(self) -> None:
        """把全部对话历史原子写入 ~/.perchlm/chat_sessions.json。"""
        try:
            payload = self._sessions_payload()
            self._sessions_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._sessions_file.with_name(self._sessions_file.name + ".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self._sessions_file)
        except Exception:
            pass

    def _parse_sessions_payload(self, raw: Any) -> Dict[str, ChatSession]:
        if not isinstance(raw, dict):
            return {}
        items = raw.get("sessions", [])
        if not isinstance(items, list):
            return {}
        param_fields = set(SamplingParams.__dataclass_fields__)
        msg_fields = set(ChatMessage.__dataclass_fields__)
        loaded: Dict[str, ChatSession] = {}
        for item in items:
            if not isinstance(item, dict):
                continue
            sid = str(item.get("session_id") or "").strip()
            if not sid or sid in loaded:
                continue
            params_raw = item.get("params") if isinstance(item.get("params"), dict) else {}
            try:
                params = SamplingParams(**{k: v for k, v in params_raw.items() if k in param_fields})
            except Exception:
                params = SamplingParams()
            messages: List[ChatMessage] = []
            raw_messages = item.get("messages")
            if isinstance(raw_messages, list):
                for m in raw_messages:
                    if not isinstance(m, dict):
                        continue
                    data = {k: v for k, v in m.items() if k in msg_fields}
                    data.setdefault("content", "")
                    if data.get("role") not in ("system", "user", "assistant"):
                        continue
                    if data.get("role") == "assistant" and not data.get("content") and not data.get("sources"):
                        continue
                    try:
                        messages.append(ChatMessage(**data))
                    except Exception:
                        continue
            title = str(item.get("title") or "对话")
            system_prompt = str(item.get("system_prompt") or BUILTIN_PROMPT_TEMPLATES["通用助手"])
            # 旧版默认系统提示要求“简洁”，会把长文请求压短；只迁移内置默认值，不动用户自定义提示。
            if system_prompt.strip() == LEGACY_GENERAL_PROMPT.strip():
                system_prompt = BUILTIN_PROMPT_TEMPLATES["通用助手"]
            loaded[sid] = ChatSession(
                session_id=sid,
                title=title,
                system_prompt=system_prompt,
                params=params,
                messages=messages,
            )
        return loaded

    def _load_sessions(self) -> None:
        if not self._sessions_file.exists():
            return
        try:
            raw = json.loads(self._sessions_file.read_text(encoding="utf-8"))
        except Exception:
            return
        loaded = self._parse_sessions_payload(raw)
        if not loaded:
            return
        self.sessions = loaded
        self.session_list.blockSignals(True)
        self.session_list.clear()
        for sess in self.sessions.values():
            self.session_list.addItem(sess.title)
        keys = list(self.sessions.keys())
        current = str(raw.get("current") or "") if isinstance(raw, dict) else ""
        row = keys.index(current) if current in self.sessions else len(keys) - 1
        self.session_list.setCurrentRow(row)
        self.session_list.blockSignals(False)
        self.current_session_id = keys[row]
        self._sync_ui_from_session(self._get_session())
        self._chat_stick_bottom = True
        self._render_chat()

    def _export_all_sessions(self) -> None:
        if not self.sessions:
            QMessageBox.information(self, "提示", "当前没有可备份的对话。")
            return
        path, _ = QFileDialog.getSaveFileName(
            self,
            "备份全部对话",
            "PerchLM_对话备份.json",
            "JSON 文件 (*.json)",
        )
        if not path:
            return
        try:
            Path(path).write_text(
                json.dumps(self._sessions_payload(), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "备份失败", str(exc))
            return
        QMessageBox.information(
            self,
            "备份成功",
            f"全部对话已导出：\n{path}\n\n换电脑后点「导入备份」即可恢复会话；"
            "模型文件需要另行下载或拷贝，分类器本机反馈按设计不随备份迁移。",
        )

    def _import_sessions_backup(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "导入对话备份",
            "",
            "JSON 文件 (*.json);;所有文件 (*.*)",
        )
        if not path:
            return
        try:
            raw = json.loads(Path(path).read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "导入失败", str(exc))
            return
        imported = self._parse_sessions_payload(raw)
        if not imported:
            QMessageBox.warning(self, "导入失败", "文件里没有可识别的对话记录。")
            return
        new_ids: List[str] = []
        for sid, session in imported.items():
            target_id = sid
            if target_id in self.sessions:
                n = len(self.sessions) + 1
                while f"sess_{n}" in self.sessions:
                    n += 1
                target_id = f"sess_{n}"
                session.session_id = target_id
            self.sessions[target_id] = session
            new_ids.append(target_id)
        self.session_list.blockSignals(True)
        self.session_list.clear()
        for sess in self.sessions.values():
            self.session_list.addItem(sess.title)
        self.session_list.blockSignals(False)
        keys = list(self.sessions.keys())
        row = keys.index(new_ids[-1]) if new_ids[-1] in keys else self.session_list.count() - 1
        self.session_list.setCurrentRow(row)  # 触发 _on_session_selected 并保存
        self.save_sessions()
        QMessageBox.information(
            self,
            "导入成功",
            f"已导入 {len(new_ids)} 个会话，已自动避开本机已有会话。",
        )

    def _create_new_session(self, title: str) -> None:
        sid = self._new_session_id()
        self.sessions[sid] = ChatSession(
            session_id=sid,
            title=title,
            system_prompt=self.sys_prompt_edit.toPlainText().strip(),
            params=self._ui_params(),
        )
        self.session_list.addItem(title)
        self.session_list.setCurrentRow(self.session_list.count() - 1)
        self.current_session_id = sid
        self._chat_stick_bottom = True
        self._render_chat()
        self.save_sessions()

    def _ui_params(self) -> SamplingParams:
        return SamplingParams(
            temperature=self.temp_sb.value(),
            top_p=self.top_p_sb.value(),
            top_k=self.top_k_sb.value(),
            max_tokens=self.max_tok_sb.value(),
            repeat_penalty=self.rep_sb.value(),
        )

    def _apply_ui_to_session(self, s: Optional[ChatSession]) -> None:
        if s is None:
            return
        s.system_prompt = self.sys_prompt_edit.toPlainText().strip()
        s.params.temperature = self.temp_sb.value()
        s.params.top_p = self.top_p_sb.value()
        s.params.top_k = self.top_k_sb.value()
        s.params.max_tokens = self.max_tok_sb.value()
        s.params.repeat_penalty = self.rep_sb.value()

    def commit_current_ui(self) -> None:
        """把右栏当前设置写回当前会话；活跃请求所用的会话不覆盖，避免中途改参数。"""
        s = self._get_session()
        if s is None:
            return
        if self._request_in_flight and s.session_id == self._request_session_id:
            return
        self._apply_ui_to_session(s)

    def _sync_ui_from_session(self, s: Optional[ChatSession]) -> None:
        """切换/加载会话时，把该会话的提示词和采样参数同步到右侧面板。"""
        if s is None:
            return
        self.sys_prompt_edit.setPlainText(s.system_prompt)
        params = s.params
        self.temp_sb.setValue(params.temperature)
        self.top_p_sb.setValue(params.top_p)
        self.top_k_sb.setValue(params.top_k)
        self.max_tok_sb.setValue(params.max_tokens)
        self.rep_sb.setValue(params.repeat_penalty)
        all_tpls = {**BUILTIN_PROMPT_TEMPLATES, **self.config.custom_prompt_templates}
        match = next(
            (name for name, text in all_tpls.items() if text.strip() == s.system_prompt.strip()),
            None,
        )
        self.tpl_cb.blockSignals(True)
        if match:
            self.tpl_cb.setCurrentText(match)
        else:
            self.tpl_cb.setCurrentIndex(-1)
        self.tpl_cb.blockSignals(False)

    def _get_session(self) -> Optional[ChatSession]:
        return self.sessions.get(self.current_session_id or "")

    def _get_request_session(self) -> Optional[ChatSession]:
        return self.sessions.get(self._request_session_id or "")

    def _maybe_get_kb_hits(self, action: str) -> list:
        """按当前问题检索本地知识库；只对问答动作使用，闲聊/澄清不注入资料。"""
        self._pending_kb_hits = []
        if (
            not self._request_kb
            or self.extension_center is None
            or action not in ("qa", "qa_with_search")
        ):
            return []
        try:
            self._pending_kb_hits = self.extension_center.kb_search(
                self._pending_query, top_k=4
            )
        except Exception:
            self._pending_kb_hits = []
        return self._pending_kb_hits

    @staticmethod
    def _kb_pseudo_sources(hits: list) -> List[WebSearchResult]:
        sources: List[WebSearchResult] = []
        for hit in hits:
            chunk = hit.chunk
            path = Path(chunk.source_path)
            url = path.resolve().as_uri() if path.exists() else str(path)
            sources.append(
                WebSearchResult(
                    title=f"本地知识库：{path.name} · 第 {chunk.page} 页",
                    url=url,
                    snippet=chunk.text[:240],
                )
            )
        return sources

    def _render_if_target_visible(self) -> None:
        if self.current_session_id == self._request_session_id:
            self._render_chat()

    def _inject_runtime_context(self, messages: list) -> list:
        """把本机当前日期/时间和联网开关状态附到用户消息末尾。

        小模型只靠系统提示容易继续报 2023 年；把运行时常量放到离问题最近的
        用户消息里，比依赖模型记忆可靠。
        """
        now = dt.datetime.now().astimezone()
        offset = now.strftime("%z")
        tz = f"UTC{offset[:3]}:{offset[3:]}" if len(offset) == 5 else "本地时区"
        weekday = "一二三四五六日"[now.weekday()]
        search_state = (
            "已开启（默认先检索；明确本地任务/高置信闲聊除外）"
            if self._request_web_search
            else "未开启"
        )
        context = (
            f"【当前本地日期时间】{now.strftime('%Y-%m-%d %H:%M')}，"
            f"星期{weekday}，{tz}。涉及日期或时间的问题必须以这个时间为准，"
            "不要使用训练数据里的旧日期。\n"
            f"【联网搜索开关】本轮{search_state}；本软件具备联网搜索能力，"
            "但只有开关开启且判断需要时才会检索网页。"
        )
        recent_parts = []
        for recent in messages[-4:]:
            if recent.get("role") != "user":
                continue
            recent_content = recent.get("content")
            if isinstance(recent_content, list):
                recent_parts.append(
                    " ".join(
                        str(part.get("text", ""))
                        for part in recent_content
                        if isinstance(part, dict) and part.get("type") == "text"
                    )
                )
            else:
                recent_parts.append(str(recent_content or ""))
        product_context = ai_product_context(" ".join(recent_parts)[:4000])
        if product_context:
            context += "\n" + product_context
        for msg in reversed(messages):
            if msg.get("role") == "user":
                content = msg.get("content")
                if isinstance(content, list):
                    content.append({"type": "text", "text": context})
                else:
                    msg["content"] = f"{content or ''}\n\n{context}"
                break
        return messages

    def _diag_record(self, stage: str, **fields: object) -> None:
        rec = getattr(self, "_diag", None)
        if rec is None:
            return
        try:
            rec.record(stage, **fields)
        except Exception:
            pass

    def _start_diag_run(self, query_text: str, *, scope: Optional[RequestScope] = None) -> None:
        """普通单模型聊天也记录一条结构化运行事件（start / search_decision / search_result / export / finish）。"""
        try:
            from perchlm.core.diagnostics import RunRecorder

            self._diag = RunRecorder()
            self._diag_started = time.monotonic()
            self._diag_stop_reason = ""
            self._diag.record(
                "start",
                kind="chat",
                model=str(getattr(self, "_request_model_name", "") or ""),
                web_search_enabled=bool(getattr(self, "_request_web_search", False)),
                kb_enabled=bool(getattr(self, "_request_kb", False)),
                deep_think=bool(getattr(self, "_request_deep_think", False)),
                query_chars=len(query_text or ""),
                history_allowed=bool(getattr(scope, "history_allowed", False)) if scope is not None else False,
                min_chars=int(getattr(scope, "min_chars", 0) or 0) if scope is not None else 0,
                file_format=str(getattr(scope, "file_format", "") or "") if scope is not None else "",
                topic=str(getattr(scope, "topic", "") or "") if scope is not None else "",
            )
        except Exception:
            self._diag = None

    def _finish_without_answer(self) -> None:
        diag = getattr(self, "_diag", None)
        if diag is not None:
            try:
                diag.record(
                    "finish",
                    kind="chat",
                    stopped_reason=self._diag_stop_reason or "unknown",
                    elapsed_ms=round((time.monotonic() - self._diag_started) * 1000, 1),
                    used_sources=len(self._pending_sources or []),
                    web_search_attempted=bool(getattr(self, "_web_search_attempted", False)),
                    error_text=str(getattr(self, "_diag_error", "") or "")[:300],
                    json_leaked=bool(getattr(self, "_diag_json_leaked", False)),
                    old_topic_hit=str(getattr(self, "_diag_old_topic_hit", "") or ""),
                    old_requirement_inherited=bool(getattr(self, "_diag_old_requirement", False)),
                )
            except Exception:
                pass
            self._diag = None
            self._diag_error = ""
            self._diag_json_leaked = False
            self._diag_old_topic_hit = ""
            self._diag_old_requirement = False
        self._request_in_flight = False
        self._request_token += 1
        self._request_session_id = None
        self._thinking_timer.stop()
        self._pending_answer_messages = None
        self._cancel_after_thought = False
        self._pending_sources = []
        self._pending_search_plan = None
        self._pending_feedback_meta = {}
        self._pending_route = None
        self.send_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)

    def _prune_retired_workers(self) -> None:
        self._retired_workers = [
            w for w in self._retired_workers if w is not None and w.isRunning()
        ]

    def _retire_current_workers(self) -> None:
        """立即取消当前请求：停止并保留仍在运行的线程，避免回调写到新请求上。"""
        for attr in ("_decision_worker", "_search_worker", "_thought_worker", "_worker"):
            worker = getattr(self, attr, None)
            if worker is None:
                continue
            request_stop = getattr(worker, "request_stop", None)
            if callable(request_stop):
                try:
                    request_stop()
                except Exception:
                    pass
            try:
                # 即使暂时还没进入 run() 也要保留引用，QThread 运行中被销毁会直接崩
                self._retired_workers.append(worker)
            except Exception:
                pass
            setattr(self, attr, None)

    def _on_session_selected(self, row: int) -> None:
        keys = list(self.sessions.keys())
        if 0 <= row < len(keys):
            self.commit_current_ui()
            self.current_session_id = keys[row]
            self.pending_images = []
            self.pending_documents = []
            self._update_attachment_status()
            self._sync_ui_from_session(self._get_session())
            self._chat_stick_bottom = True
            self._render_chat()
            self.save_sessions()

    def _on_rename_session(self) -> None:
        s = self._get_session()
        if not s:
            return
        name, ok = QInputDialog.getText(self, "重命名对话", "新标题：", text=s.title)
        if ok and name.strip():
            s.title = name.strip()
            item = self.session_list.currentItem()
            if item:
                item.setText(s.title)
            self.save_sessions()

    def _on_delete_session(self) -> None:
        if len(self.sessions) <= 1:
            return
        row = self.session_list.currentRow()
        keys = list(self.sessions.keys())
        if not (0 <= row < len(keys)):
            return
        removed_id = keys[row]
        if self._request_in_flight and removed_id == self._request_session_id:
            QMessageBox.information(self, "正在生成", "这个会话正在生成回答，先停止生成或等它完成再删除。")
            return
        answer = QMessageBox.question(
            self,
            "确认删除会话",
            "确定要删除这个会话吗？删除后无法恢复（可先通过“更多 → 备份全部对话”保留副本）。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        del self.sessions[removed_id]
        self.session_list.blockSignals(True)
        self.session_list.takeItem(row)
        self.session_list.blockSignals(False)
        if self.current_session_id == removed_id or not self.current_session_id:
            if self.session_list.count() > 0:
                new_row = min(row, self.session_list.count() - 1)
                self.session_list.setCurrentRow(new_row)
            else:
                self.current_session_id = None
        self.save_sessions()

    def _on_clear_context(self) -> None:
        if self._request_in_flight and self.current_session_id == self._request_session_id:
            QMessageBox.information(self, "正在生成", "当前会话正在生成回答，先停止生成或等它完成再清空上下文。")
            return
        s = self._get_session()
        if s:
            s.clear_context()
            self._render_chat()
            self.save_sessions()

    def _apply_template(self, name: str) -> None:
        all_tpls = {**BUILTIN_PROMPT_TEMPLATES, **self.config.custom_prompt_templates}
        if name in all_tpls:
            self.sys_prompt_edit.setPlainText(all_tpls[name])

    def _model_vision_ready(self) -> bool:
        if not self._active_model_path:
            return False
        ok, _reason = vision_support_status(Path(self._active_model_path))
        return ok

    def _refresh_upload_menu(self) -> None:
        self.upload_menu.clear()
        vision_ok = self._model_vision_ready()
        vision_reason = ""
        if self._active_model_path:
            _ok, vision_reason = vision_support_status(Path(self._active_model_path))
        else:
            vision_reason = "尚未选择本地模型"

        def add_action(label: str, enabled: bool, tip: str, slot) -> None:
            action = QAction(label, self.upload_menu)
            action.setEnabled(enabled)
            action.setToolTip(tip)
            if enabled and slot is not None:
                action.triggered.connect(slot)
            self.upload_menu.addAction(action)

        add_action(
            "图片（视觉模型）" + ("" if vision_ok else " — 当前模型无法识别"),
            vision_ok,
            "当前模型支持图片输入" if vision_ok else f"无法选择：{vision_reason}",
            self._on_pick_image,
        )
        add_action("文本 / 代码文件", True, "TXT / MD / JSON / CSV / PY / 日志等纯文本文件", self._on_pick_text)
        add_action("PDF 文档", True, "提取 PDF 文字层；扫描件暂不支持 OCR", self._on_pick_pdf)
        add_action("音频 / 视频 — 当前版本不支持", False, "当前版本不支持音频/视频文件", None)
        self.upload_btn.setToolTip(
            "支持文本/代码、PDF 文件；图片仅在视觉模型并配置 mmproj 时可用"
            if vision_ok
            else f"文本/代码、PDF 可上传；图片不可用：{vision_reason}"
        )

    def _update_attachment_status(self) -> None:
        image_count = len(self.pending_images)
        doc_count = len(self.pending_documents)
        total = image_count + doc_count
        vision_issue = bool(self._active_model_path and image_count and not self._model_vision_ready())
        text = "未附加" if total == 0 else f"已附加 {total} 个"
        if vision_issue:
            text += " · 图片不可识别"
        self.img_status_lbl.setText(text)
        names = [Path(p).name for p in self.pending_images]
        names += [str(d.get("name") or d.get("path") or "") for d in self.pending_documents]
        self.img_status_lbl.setToolTip(
            ("已附加：" + "；".join(n for n in names if n)) if names else "还没有附加文件；支持文本、代码、PDF，图片需视觉模型。"
        )

    def _on_pick_image(self) -> None:
        ok, reason = vision_support_status(Path(self._active_model_path)) if self._active_model_path else (False, "尚未选择本地模型")
        if not ok:
            QMessageBox.information(self, "当前模型无法识别图片", reason + "\n\n请选择视觉模型并配置 mmproj，或改用文本/代码/PDF 文件。")
            return
        files, _ = QFileDialog.getOpenFileNames(self, "选择图片", "", "图片 (*.png *.jpg *.jpeg *.webp)")
        if files:
            self.pending_images = files
            self._update_attachment_status()

    def _on_pick_text(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "选择文本/代码文件",
            "",
            "文本/代码 (*.txt *.md *.markdown *.json *.csv *.py *.js *.ts *.java *.c *.cpp *.h *.hpp *.html *.css *.xml *.yaml *.yml *.log);;所有文件 (*.*)",
        )
        for path in files:
            try:
                text, truncated = read_text_attachment(Path(path))
            except Exception as exc:  # noqa: BLE001
                QMessageBox.warning(self, "文件读取失败", f"{Path(path).name}：{exc}")
                continue
            if not text.strip():
                QMessageBox.information(self, "文件为空", f"{Path(path).name} 没有可读取的文本内容。")
                continue
            self.pending_documents.append(
                {"name": Path(path).name, "text": text, "truncated": truncated}
            )
        self._update_attachment_status()

    def _on_pick_pdf(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(self, "选择 PDF 文档", "", "PDF 文档 (*.pdf)")
        for path in files:
            try:
                text, truncated = read_pdf_attachment(Path(path))
            except Exception as exc:  # noqa: BLE001
                QMessageBox.warning(self, "PDF 读取失败", f"{Path(path).name}：{exc}")
                continue
            if not text.strip():
                QMessageBox.warning(
                    self,
                    "没有提取到文字",
                    f"{Path(path).name} 没有文本层，可能是扫描件；当前版本不支持 OCR，无法作为文本附件。",
                )
                continue
            self.pending_documents.append(
                {"name": Path(path).name, "text": text, "truncated": truncated}
            )
        self._update_attachment_status()

    def _format_pending_documents(self) -> str:
        if not self.pending_documents:
            return ""
        parts = ["【用户上传的文件内容】"]
        remaining = 16000
        for index, doc in enumerate(self.pending_documents, 1):
            text = str(doc.get("text") or "")
            if remaining <= 0:
                parts.append(f"[文件 {index}：{doc.get('name', '')}] 内容因总长度限制未加入。")
                continue
            if len(text) > remaining:
                text = text[:remaining].rstrip() + "\n（总长度超限，已截断）"
            remaining -= len(text)
            parts.append(f"[文件 {index}：{doc.get('name', '')}]\n{text}")
        parts.append("【文件内容结束】")
        return "\n\n".join(parts)

    def _thinking_dots_text(self) -> str:
        return "." * (self._thinking_dots % 4)

    def _on_chat_scrollbar_value_changed(self, value: int) -> None:
        """记录“用户是否往上翻了”的状态。

        只有用户滚动（滚轮/拖动/点轨道）或我们恢复旧位置时才会走到这里；
        程序自动贴底时 _chat_scroll_programmatic=True，不会改变粘底状态。
        """
        if getattr(self, "_chat_scroll_programmatic", False):
            return
        bar = self.chat_display.verticalScrollBar()
        # 离底部超过几个像素就算用户在看历史，暂停自动跟随；滚回底部再恢复。
        self._chat_stick_bottom = value >= bar.maximum() - 4

    def _scroll_chat_to_bottom(self) -> None:
        bar = self.chat_display.verticalScrollBar()
        self._chat_scroll_programmatic = True
        try:
            bar.setValue(bar.maximum())
        finally:
            self._chat_scroll_programmatic = False

    def _schedule_chat_scroll_to_bottom(self) -> None:
        """内容增长后 Qt 的滚动范围常常晚一拍才更新：下一轮事件循环再贴底。"""
        if getattr(self, "_chat_scroll_pending", False):
            return
        self._chat_scroll_pending = True

        def _do_scroll() -> None:
            self._chat_scroll_pending = False
            if getattr(self, "_chat_stick_bottom", True):
                self._scroll_chat_to_bottom()

        QTimer.singleShot(0, _do_scroll)

    def _scroll_chat_to_latest(self) -> None:
        """打开/切换会话时强制停在最新一条消息，并恢复自动跟随。"""
        self._chat_stick_bottom = True
        self._scroll_chat_to_bottom()
        self._schedule_chat_scroll_to_bottom()



    def _on_chat_anchor_clicked(self, url: QUrl) -> None:
        scheme = url.scheme()
        path = url.path()
        # Kit 卡片按钮传 QUrl("retry_simple:3")：Qt 会把无 // 的串当成相对路径（scheme 为空、
        # path 为整串），所有分支都会静默落空。这里统一从原始串还原 scheme/path。
        if not scheme and ":" in path:
            # 注意：QUrl("retry_same:1").toString() 是空串，原始串只在 path() 里
            scheme, _, path = path.partition(":")
        if scheme in ("openfile", "openfolder", "openwith"):
            try:
                parts = path.split(":")
                idx = int(parts[0])
                file_idx = int(parts[1]) if len(parts) > 1 and parts[1] else 0
            except ValueError:
                return
            s = self._get_session()
            if not s or not (0 <= idx < len(s.messages)):
                return
            paths = generated_file_paths(str(getattr(s.messages[idx], "content", "") or ""))
            if not (0 <= file_idx < len(paths)):
                QMessageBox.information(self, "没有文件记录", "这条回答里没有可定位的已生成文件。")
                return
            target = Path(paths[file_idx])
            if scheme == "openfile":
                if not target.is_file():
                    QMessageBox.information(self, "文件已不在原位置", "文件已不在原位置，可能被移动或删除了。")
                    return
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))
                return
            if scheme == "openwith":
                if not target.is_file():
                    QMessageBox.information(self, "文件已不在原位置", "文件已不在原位置，可能被移动或删除了。")
                    return
                from perchlm.ui.pages.file_actions import open_with_dialog

                open_with_dialog(target)
                return
            if not target.exists():
                QMessageBox.information(self, "文件已不在原位置", "文件已不在原位置，可能被移动或删除了。")
                return
            from perchlm.ui.pages.file_actions import reveal_in_explorer

            reveal_in_explorer(target)
            return
        if scheme == "reason":
            try:
                idx = int(path)
            except ValueError:
                return
            s = self._get_session()
            if s and 0 <= idx < len(s.messages):
                key = (s.session_id, idx)
                if key in self._reasoning_expanded:
                    self._reasoning_expanded.discard(key)
                else:
                    self._reasoning_expanded.add(key)
                self._render_chat()
            return
        if scheme in ("details", "copydetails"):
            try:
                idx = int(path)
            except ValueError:
                return
            s = self._get_session()
            if not s or not (0 <= idx < len(s.messages)):
                return
            key = (s.session_id, idx)
            if scheme == "details":
                if key in self._run_details_expanded:
                    self._run_details_expanded.discard(key)
                    self._render_chat()
                else:
                    self._run_details_expanded.add(key)
                    self._render_chat()
                    # 展开后滚动定位到该条消息的运行详情区
                    QTimer.singleShot(
                        0, lambda: self.chat_display.scrollToAnchor(f"rundetails-{idx}")
                    )
            else:
                QApplication.clipboard().setText(str(s.messages[idx].content or ""))
                self.web_status_lbl.setText("原始运行日志已复制到剪贴板")
            return
        if scheme in ("retry_simple", "retry_same"):
            try:
                idx = int(path)
            except ValueError:
                return
            self._retry_from_message(idx, simplified=(scheme == "retry_simple"))
            return
        if scheme in ("sources", "feedback", "save"):
            try:
                idx = int(path)
            except ValueError:
                return
            s = self._get_session()
            if s and 0 <= idx < len(s.messages):
                if scheme == "sources":
                    self._show_sources_dialog(s.messages[idx].sources)
                elif scheme == "feedback":
                    self._show_feedback_dialog(s.messages[idx].feedback)
                else:
                    self._save_assistant_message(s.messages[idx])
            return
        if scheme in ("http", "https"):
            QDesktopServices.openUrl(url)

    def _retry_from_message(self, idx: int, *, simplified: bool = False) -> None:
        """从失败消息恢复重跑：简化模式关闭双模型与深度思考，保留原问题。"""
        s = self._get_session()
        if not s or not (0 <= idx < len(s.messages)):
            return
        if self._request_in_flight or self._collab_worker is not None or self._is_busy():
            QMessageBox.information(self, "正在处理", "请等当前回答结束或先停止，再重试。")
            return
        prompt = ""
        for msg in reversed(s.messages[:idx]):
            if getattr(msg, "role", "") == "user":
                prompt = str(getattr(msg, "content", "") or "").strip()
                break
        if not prompt:
            QMessageBox.information(self, "无法重试", "没有找到这条回答对应的原始问题。")
            return
        if simplified:
            self.collab_cb.setChecked(False)
            self.deep_think_cb.setChecked(False)
            prompt = self._simplify_retry_prompt(prompt)
            self._sync_mode_from_options()
        self.prompt_input.setPlainText(prompt)
        self._on_send()
        if simplified:
            # 界面明示简化后的任务描述（新用户气泡里同样是这段改写后的请求）
            first_line = prompt.splitlines()[0] if prompt else ""
            self.web_status_lbl.setText("已按简化任务重试：" + first_line[:160])

    def _simplify_retry_prompt(self, prompt: str) -> str:
        """简化任务重试：缩短篇幅、降低产出要求（只改写要发送的请求文本，不动后端语义）。"""
        text = " ".join(str(prompt or "").split())
        # 1) 显式字数要求压到 200 字以内（如“400 字”“不少于 1200 字”）
        text = re.sub(r"(?:不少于|至少|大约|约|共|写)?\s*\d+\s*(?:字|词|words?)", "200字以内", text)
        # 2) 文件/排版类产出要求，改成只给文字稿
        text = re.sub(r"[（(]\s*(?:Word|word|PPT|Excel|docx|pptx)[^）)]*[）)]", "", text)
        text = re.sub(
            r"(?:生成|输出|导出|整理成|写成|做成)(?:一份|一个)?\s*(?:Word|word|PPT|Excel|docx|pptx)?\s*(?:报告|文档|文件|表格|演示|总结)?",
            "直接写出简短文字稿",
            text,
        )
        text = re.sub(r"(?:按章节|分章节|按小节|详细展开|逐章)", "列 3–5 条要点", text)
        if len(text) > 240:
            text = text[:240].rstrip("，、；;,. ") + "…"
        return text + "\n\n（简化任务：缩短篇幅、只保留核心要点，直接给出文字稿，不生成文件、不调用工具。）"

    def _show_sources_dialog(self, sources: List[Dict[str, str]]) -> None:
        dlg = QDialog(self)
        dlg.setWindowTitle("参考来源")
        fit_dialog(dlg, 620, 440)
        layout = QVBoxLayout(dlg)
        browser = QTextBrowser()
        browser.setOpenExternalLinks(True)
        parts = ["<div style='font-family:Microsoft YaHei UI;'>"]
        from perchlm.ui.theme import T as _T_TOKENS

        for i, src in enumerate(sources, 1):
            title = html.escape(str(src.get("title", "")))
            raw_url = str(src.get("url", ""))
            link = html.escape(raw_url, quote=True)
            snippet = html.escape(str(src.get("snippet", ""))).replace("\n", "<br>")
            if raw_url.lower().startswith(("http://", "https://")):
                title_html = f"<a href='{link}' style='color:{_T_TOKENS.accent};'>{title}</a>"
            else:
                title_html = title
            parts.append(
                f"<p><b>{i}. {title_html}</b><br>"
                f"<span style='color:{_T_TOKENS.text};'>{snippet}</span><br>"
                f"<span style='color:{_T_TOKENS.text3};'>{link}</span></p>"
            )
        parts.append("</div>")
        browser.setHtml("".join(parts))
        layout.addWidget(browser)
        close_btn = QPushButton("关闭")
        close_btn.clicked.connect(dlg.accept)
        layout.addWidget(close_btn, alignment=Qt.AlignmentFlag.AlignRight)
        dlg.exec()

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        """输入框内：回车直接发送，Shift+回车换行。"""
        if obj is self.prompt_input and event.type() == QEvent.Type.KeyPress:
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                    return False
                self._on_send()
                return True
        return super().eventFilter(obj, event)

    def _is_generating(self) -> bool:
        return bool(self._worker is not None and self._worker.isRunning())

    def _is_searching(self) -> bool:
        return bool(self._search_worker is not None and self._search_worker.isRunning())

    def _is_deciding(self) -> bool:
        return bool(self._decision_worker is not None and self._decision_worker.isRunning())

    def _is_thinking(self) -> bool:
        return bool(self._thought_worker is not None and self._thought_worker.isRunning())

    def _on_thinking_tick(self) -> None:
        if not self._request_in_flight:
            self._thinking_timer.stop()
            return
        s = self._get_request_session()
        if s and s.messages:
            last = s.messages[-1]
            if last.role == "assistant" and last.content:
                self._thinking_timer.stop()
                return
        # 不在这里重绘聊天区；生成期间任何周期性整页 setHtml 都会造成文字抖动/重影。
        # “正在思考”使用静态提示，正文到达后再通过增量光标更新。
        return

    def _is_busy(self) -> bool:
        return (
            self._request_in_flight
            or self._is_generating()
            or self._is_searching()
            or self._is_deciding()
            or self._is_thinking()
        )

    def is_busy(self) -> bool:
        """供其他页面查询当前是否有对话请求在跑。"""
        return self._is_busy()

    def _on_send(self) -> None:
        if hasattr(self, "collab_cb") and (
            self.collab_cb.isChecked()
            or (hasattr(self, "project_cb") and self.project_cb.isChecked())
        ):
            self._on_send_collab()
            return
        s = self._get_session()
        raw_text = self.prompt_input.toPlainText().strip()
        has_attachments = bool(self.pending_images or self.pending_documents)
        if not s or (not raw_text and not has_attachments):
            return
        if self.pending_images and not self._model_vision_ready():
            reason = vision_support_status(Path(self._active_model_path))[1] if self._active_model_path else "尚未选择模型"
            QMessageBox.information(self, "当前模型无法识别图片", reason + "；请移除图片或改用文本/代码/PDF 文件。")
            return
        if self._is_busy():
            return
        self._chat_stick_bottom = True
        query_text = raw_text or (
            "请分析这张图片。" if self.pending_images else "请阅读并分析上传的文件。"
        )
        auto_kind = self._resolve_file_kind(str(self.auto_file_cb.currentData() or ""), query_text)
        self._pending_auto_file_kind = auto_kind
        self._remember_explicit_memory(query_text)
        scope = self._build_request_scope(query_text, s)
        self._request_scope = scope
        self._pending_export_scope = scope
        self._refresh_scope_banner()
        format_note = self._auto_file_format_note(auto_kind)
        document_context = self._format_pending_documents()
        message_content = (
            query_text
            + ("\n\n" + format_note if format_note else "")
            + ("\n\n" + document_context if document_context else "")
        )
        self._prune_retired_workers()
        self._request_token += 1
        self._request_in_flight = True
        self._request_session_id = self.current_session_id
        self._request_endpoint_url = self.endpoint_in.text().strip().rstrip("/") + "/chat/completions"
        self._request_api_key = self.api_key
        self._request_web_search = self.web_search_cb.isChecked()
        self._web_search_attempted = False
        self._request_kb = self.kb_cb.isChecked() and self.extension_center is not None
        self._request_deep_think = self.deep_think_cb.isChecked()
        self._request_model_name = Path(self._active_model_path).name if self._active_model_path else ""
        self._request_model_is_reasoning = is_reasoning_model(self._request_model_name)
        # Ollama 的 OpenAI 兼容接口需要模型 tag（例如 qwen2.5:7b），不能用文件名 "local"。
        # 若接口指向 Ollama（默认 11434）且没选本地 GGUF 模型，自动取第一个已安装模型。
        if "11434" in (self.endpoint_in.text() or "") and not self._request_model_name:
            try:
                from perchlm.core.model_capabilities import OllamaAdapter

                _base = self.endpoint_in.text().strip().split("/v1")[0]
                _ollama_models = OllamaAdapter(_base, timeout=0.8).list_models()
                if _ollama_models:
                    self._request_model_name = _ollama_models[0]
            except Exception:
                pass
        self._start_diag_run(query_text, scope=scope)
        self._pending_answer_messages = None
        self._cancel_after_thought = False
        self._generation_started_at = 0.0
        self._thinking_dots = 0
        self._apply_ui_to_session(s)
        s.messages.append(
            ChatMessage(role="user", content=message_content, image_paths=list(self.pending_images))
        )
        self.pending_images.clear()
        self.pending_documents.clear()
        self._update_attachment_status()
        self.prompt_input.clear()
        self._render_chat()
        self.save_sessions()
        self._pending_sources = []
        self._pending_kb_hits = []
        self._pending_query = query_text
        self._pending_search_query = ""
        self._pending_search_plan = None
        self._pending_route = None
        self._pending_feedback_meta = {}
        self.web_status_lbl.setText("本地模型正在理解你的消息...")
        self.infer_metrics_lbl.setText("本轮推理：正在生成，完成后显示缓存命中与生成速度")
        self.send_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self._thinking_timer.start()

        # 每次发送都由本地模型做语义分类（独立调用），是否真正联网取决于显式联网开关
        url = self._request_endpoint_url
        model_name = self._request_model_name
        strong_config = {
            "enabled": bool(self.config.strong_classifier_enabled),
            "base_url": self.config.strong_classifier_base_url,
            "api_key": self.config.strong_classifier_api_key,
            "model": self.config.strong_classifier_model,
        }
        self._decision_worker = _SearchDecisionWorker(
            query_text, url, self._request_api_key, model_name=model_name, strong_config=strong_config
        )
        token = self._request_token
        self._decision_worker.done_sig.connect(
            lambda decision, error, t=token: self._on_search_decision_done(decision, error, t)
        )
        self._decision_worker.start()

    def _on_project_workspace_browse(self) -> None:
        start = self.project_dir_in.text().strip() or str(DEFAULT_APP_HOME / "projects")
        path = QFileDialog.getExistingDirectory(self, "选择本地项目工作区", start)
        if path:
            self.project_dir_in.setText(path)
            self.web_status_lbl.setText(f"项目工作区已选：{path}")

    def _on_project_workspace_open(self) -> None:
        raw = self.project_dir_in.text().strip()
        path = Path(raw).expanduser() if raw else (DEFAULT_APP_HOME / "projects" / "local_workspace")
        try:
            path.mkdir(parents=True, exist_ok=True)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "工作区不可用", str(exc))
            return
        self.project_dir_in.setText(str(path))
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def _start_web_search(self) -> None:
        proxy = (
            self.config.global_proxy_url
            if (self.config.global_proxy_enabled and self.config.global_proxy_url)
            else None
        )
        self._web_search_attempted = True
        search_query = self._pending_search_query or normalize_search_query(self._pending_query) or self._pending_query
        self._search_worker = _WebSearchWorker(
            search_query,
            proxy,
            api_url=self.config.search_api_url,
            api_key=self.config.search_api_key,
            ttl_seconds=float(getattr(self.config, "search_cache_ttl_minutes", 30) or 0) * 60.0,
            allowed_domains=list(getattr(self.config, "search_allowed_domains", []) or []),
            blocked_domains=list(getattr(self.config, "search_blocked_domains", []) or []),
        )
        token = self._request_token
        self._search_worker.done_sig.connect(
            lambda query, results, error, t=token: self._on_web_search_done(query, results, error, t)
        )
        self._search_worker.start()

    def _on_search_decision_done(self, decision: object, error: str, token: Optional[int] = None) -> None:
        if token is not None and token != self._request_token:
            return
        s = self._get_request_session()
        if not s:
            self._finish_without_answer()
            return
        query = self._pending_query
        if not isinstance(decision, RoutingDecision):
            decision = RoutingDecision(
                action="qa",
                need_search=False,
                casual=False,
                confidence=0.0,
                reason="分类服务异常，已保守不联网",
                source="fallback",
                tier="medium",
                model_name="",
                query=query,
                error=error,
            )
        previous_user = ""
        for m in reversed(s.messages[:-1]):
            if m.role == "user" and (m.content or "").strip():
                previous_user = m.content.strip()
                break
        plan = plan_search(query, previous_user)
        self._pending_search_plan = plan
        # 用户曾明确给这条问题反馈“需要联网”时，反馈优先级高于本地豁免。
        try:
            for example in UserFewShotStore().records:
                if example.text.strip() == query.strip() and example.need_search:
                    plan.local_only = False
                    plan.need_search = True
                    break
        except Exception:
            pass
        note = ""
        cfg_tier = TIER_CONFIG.get(decision.tier, TIER_CONFIG["medium"])
        classifier_casual_skip = (
            decision.casual
            and decision.action in ("casual_chat", "complain")
            and decision.confidence >= cfg_tier.accept_threshold
            and not plan.need_search
        )
        if not self._request_web_search:
            if decision.action == "qa_with_search":
                decision.action = "qa"
                decision.need_search = False
                decision.source = "conservative"
                note = "联网搜索未开启，本轮不发起搜索"
        elif plan.local_only or classifier_casual_skip:
            # 默认联网策略只允许“高置信本地豁免”跳过；其余一律走默认检索。
            if decision.action == "qa_with_search":
                decision.action = "qa"
            decision.need_search = False
            decision.source = "plan-local" if plan.local_only else "classifier-casual"
            decision.reason = (
                f"{decision.reason}；{plan.reason}，本地豁免不检索"
                if plan.local_only
                else f"{decision.reason}；高置信度闲聊，本轮不检索"
            )
            note = "本轮按本地任务/高置信闲聊处理，不联网"
        else:
            # 默认联网：分类器只能减少“明显本地”的检索，不能否决未知事实。
            decision.action = "qa_with_search"
            decision.need_search = True
            decision.casual = False
            decision.source = "plan-default"
            decision.reason = (
                f"{decision.reason}；{plan.reason}，联网模式下默认检索"
                if decision.reason
                else f"{plan.reason}，联网模式下默认检索"
            )
            note = "联网模式：默认先检索"
        self._pending_route = decision
        self._pending_feedback_meta = decision.feedback_meta()
        self._pending_feedback_meta["search_query"] = plan.search_query
        self._pending_feedback_meta["search_intent"] = plan.intent
        pending_search_query = plan.search_query or build_search_query(query, previous_user)
        cleaned_query = clean_agent_search_query(query)
        if cleaned_query and len(cleaned_query) < len(pending_search_query):
            # “收集……做一个报表”这类指令只取搜索关键词，别把“做一个报表”塞给搜索引擎。
            pending_search_query = cleaned_query
        self._pending_search_query = pending_search_query
        self._diag_record(
            "search_decision",
            action=str(getattr(decision, "action", "") or ""),
            need_search=bool(getattr(decision, "need_search", False)),
            source=str(getattr(decision, "source", "") or ""),
            reason=str(getattr(decision, "reason", "") or "")[:240],
            query=str(pending_search_query or "")[:120],
        )
        kb_hits = self._maybe_get_kb_hits(decision.action)
        if decision.action == "qa_with_search":
            shown_query = self._pending_search_query or query
            self.web_status_lbl.setText(f"正在联网搜索：{shown_query[:40]}...")
            self._start_web_search()
            return
        if decision.action == "clarify":
            self.web_status_lbl.setText("模型不太确定，先向你确认一下")
        elif decision.action in ("casual_chat", "complain"):
            self.web_status_lbl.setText("轻松闲聊")
        elif note:
            self.web_status_lbl.setText(note)
        else:
            self.web_status_lbl.setText("直接本地回答")
        messages = s.build_openai_messages(is_vision_model=self._model_vision_ready())
        apply_action_template(messages, decision.action, s.system_prompt)
        if kb_hits and self.extension_center is not None:
            kb_context = self.extension_center.build_kb_context(kb_hits, start_index=1)
            messages = attach_search_context(messages, kb_context)
            self._pending_sources = self._kb_pseudo_sources(kb_hits)
        messages = self._with_scope_memories(messages, self._request_scope)
        self._start_generation(messages)

    def _show_feedback_dialog(self, meta: Dict[str, object]) -> None:
        if not meta:
            return
        query = str(meta.get("query", ""))
        dlg = QDialog(self)
        dlg.setWindowTitle("判断有误")
        fit_dialog(dlg, 580, 470)
        layout = QVBoxLayout(dlg)
        q_lbl = QLabel(f"用户消息：\n{query[:500]}")
        q_lbl.setWordWrap(True)
        layout.addWidget(q_lbl)
        info = QLabel(
            f"本次动作：{meta.get('action', '')}\n"
            f"need_search：{'是' if meta.get('need_search') else '否'}    "
            f"casual：{'是' if meta.get('casual') else '否'}    "
            f"置信度：{float(meta.get('confidence', 0.0)):.2f}\n"
            f"来源：{meta.get('source', '')}    模型档位：{meta.get('tier', '')}\n"
            f"检索意图：{meta.get('search_intent', '')}    检索词：{meta.get('search_query', '')}\n"
            f"理由：{meta.get('reason', '')}"
        )
        info.setWordWrap(True)
        info.setObjectName("AccentText")
        layout.addWidget(info)
        form = QFormLayout()
        need_cb = QCheckBox("正确判断：需要联网")
        need_cb.setChecked(bool(meta.get("need_search")))
        casual_cb = QCheckBox("正确判断：闲聊 / 整活")
        casual_cb.setChecked(bool(meta.get("casual")))
        note_in = QLineEdit()
        note_in.setPlaceholderText("可补一句说明（可选）")
        form.addRow("是否联网：", need_cb)
        form.addRow("是否闲聊整活：", casual_cb)
        form.addRow("补充说明：", note_in)
        layout.addLayout(form)
        tip = QLabel(
            "反馈只保存在本机 ~/.perchlm/user_fewshot.json，用于后续分类的动态 few-shot 提示，"
            "不会改动模型文件，也不会跨电脑迁移。"
        )
        tip.setWordWrap(True)
        tip.setObjectName("Faint")
        layout.addWidget(tip)
        btns = QHBoxLayout()
        btns.addStretch()
        cancel_btn = QPushButton("取消")
        save_btn = QPushButton("保存反馈")
        save_btn.setObjectName("Primary")
        cancel_btn.clicked.connect(dlg.reject)
        save_btn.clicked.connect(dlg.accept)
        btns.addWidget(cancel_btn)
        btns.addWidget(save_btn)
        layout.addLayout(btns)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        correct_need = need_cb.isChecked()
        correct_casual = casual_cb.isChecked()
        if correct_need and correct_casual:
            QMessageBox.warning(self, "反馈矛盾", "闲聊/整活按规则不联网；请只保留一个判断为“是”，或修改后再保存。")
            return
        try:
            store = UserFewShotStore()
            action = store.add_or_update(query, correct_need, correct_casual, note_in.text().strip())
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "保存失败", str(exc))
            return
        try:
            ClassifierStats().record_feedback(bool(meta.get("need_search")), correct_need)
        except Exception:
            pass
        QMessageBox.information(
            self,
            "反馈已保存",
            f"已记录本次分类修正（{'新增' if action == 'added' else '更新'}），后续分类会自动参考。",
        )

    def open_optimization_dialog(self) -> None:
        from perchlm.ui.theme import T as _T_TOKENS

        active_model = Path(self._active_model_path).name if self._active_model_path else "（未检测到本地模型）"
        cls_model_name = (
            self.config.strong_classifier_model
            if self.config.strong_classifier_enabled
            else (self._active_model_path or "")
        )
        tier = parse_model_tier(cls_model_name)
        cfg = TIER_CONFIG[tier]
        store_stats = UserFewShotStore().stats()
        strong_state = (
            f"开启（模型：{self.config.strong_classifier_model or '未配置'}）"
            if self.config.strong_classifier_enabled
            else "关闭（默认）"
        )
        dlg = QDialog(self)
        dlg.setWindowTitle("联网判断优化")
        fit_dialog(dlg, 680, 520)
        layout = QVBoxLayout(dlg)
        info = QLabel(
            f"回答模型：{active_model}\n"
            f"分类模型：{('强模型兜底' if self.config.strong_classifier_enabled else '本地模型（独立调用）')}\n"
            f"模型档位：{tier} | 采信阈值 {cfg.accept_threshold:.2f} | 兜底阈值 {cfg.fallback_threshold:.2f} | "
            f"本机样例上限 {cfg.max_user_examples} 条\n"
            f"强模型兜底分类：{strong_state}\n"
            f"本机反馈库：{store_stats['records']} 条（casual {store_stats['casual']} / 联网 {store_stats['need_search']} / 命中 {store_stats['hits']}）\n\n"
            f"{ClassifierStats().summary()}\n"
            "误搜率/漏搜率按已纠错样本计算；兜底占比按全部分类计算。"
        )
        info.setWordWrap(True)
        info.setStyleSheet(f"color: {_T_TOKENS.text};")
        layout.addWidget(info)
        result_lbl = QLabel("尚未运行离线评测。")
        result_lbl.setWordWrap(True)
        result_lbl.setObjectName("AccentText")
        eval_btn = QPushButton("运行离线评测集（14 条）")
        eval_btn.setObjectName("Primary")
        layout.addWidget(eval_btn)
        layout.addWidget(result_lbl, stretch=1)
        close_btn = QPushButton("关闭")
        close_btn.clicked.connect(dlg.accept)
        layout.addWidget(close_btn, alignment=Qt.AlignmentFlag.AlignRight)
        self._eval_dialog = dlg
        self._eval_result_lbl = result_lbl
        self._eval_btn = eval_btn
        eval_btn.clicked.connect(lambda: self._run_offline_eval(eval_btn, result_lbl))
        dlg.exec()
        self._eval_dialog = None
        self._eval_result_lbl = None
        self._eval_btn = None

    def _run_offline_eval(self, eval_btn: QPushButton, result_lbl: QLabel) -> None:
        if self._eval_worker is not None and self._eval_worker.isRunning():
            return
        eval_btn.setEnabled(False)
        result_lbl.setText("正在运行离线评测集（14 条），需要几十秒...")
        url = self.endpoint_in.text().strip().rstrip("/") + "/chat/completions"
        model_name = Path(self._active_model_path).name if self._active_model_path else ""
        strong_config = {
            "enabled": bool(self.config.strong_classifier_enabled),
            "base_url": self.config.strong_classifier_base_url,
            "api_key": self.config.strong_classifier_api_key,
            "model": self.config.strong_classifier_model,
        }
        self._eval_worker = _EvalWorker(url, self.api_key, model_name, strong_config)
        self._eval_worker.done_sig.connect(self._on_eval_done)
        self._eval_worker.start()

    def _on_eval_done(self, report: object, error: str) -> None:
        try:
            if self._eval_btn is not None:
                self._eval_btn.setEnabled(True)
            if self._eval_result_lbl is None:
                return
            if isinstance(report, EvalReport):
                lines = [report.summary(), ""]
                for d in report.details:
                    if d["got_need_search"] != d["expected_need_search"] or d["got_casual"] != d["expected_casual"]:
                        lines.append(
                            f"✗ {d['query']}：期望 need_search={d['expected_need_search']}/casual={d['expected_casual']}，"
                            f"实际 need_search={d['got_need_search']}/casual={d['got_casual']}"
                            f"（{d['action']}，conf {d['confidence']:.2f}）"
                        )
                if len(lines) == 2:
                    lines.append("14 条基线样本全部符合预期。")
                self._eval_result_lbl.setText("\n".join(lines))
            else:
                self._eval_result_lbl.setText(f"评测失败：{error}")
        except RuntimeError:
            pass

    def _on_web_search_done(self, query: str, results: list, error: str, token: Optional[int] = None) -> None:
        if token is not None and token != self._request_token:
            return
        s = self._get_request_session()
        if not s:
            self._finish_without_answer()
            return
        self._diag_record(
            "search_result",
            query=str(query or "")[:120],
            results=len(results or []),
            error=str(error or "")[:240],
        )
        messages = s.build_openai_messages(is_vision_model=self._model_vision_ready())
        original_query = self._pending_query or query
        kb_hits = self._pending_kb_hits if self._request_kb and self.extension_center else []
        # 先用检索计划做相关性门禁；搜索引擎返回的泛首页/城市百科不进入上下文。
        if results and self._pending_search_plan is not None:
            filtered = filter_search_results(self._pending_search_plan, results)
            if filtered:
                results = filtered
            else:
                # 严格过滤全空时不要表现成“联网失败”；保留排名靠前的 3 条，
                # 交给模型按“不得编造”的约束谨慎使用。
                results = results[:3]
        if results:
            enrich_search_results(
                results,
                proxy_url=(
                    self.config.global_proxy_url
                    if (self.config.global_proxy_enabled and self.config.global_proxy_url)
                    else None
                ),
            )
            web_context = build_search_context(original_query, results)
            combined_context = web_context
            combined_sources = list(results)
            if kb_hits and self.extension_center is not None:
                kb_context = self.extension_center.build_kb_context(
                    kb_hits, start_index=len(results) + 1
                )
                combined_context = web_context + "\n\n" + kb_context
                combined_sources += self._kb_pseudo_sources(kb_hits)
            messages = attach_search_context(messages, combined_context)
            self._pending_sources = combined_sources
            self.web_status_lbl.setText(f"已搜索 {len(results)} 条，正在生成...")
            action = "qa_with_search"
        else:
            self._pending_sources = []
            action = "qa"
            if self._pending_route is not None:
                self._pending_route.action = "qa"
                self._pending_feedback_meta = self._pending_route.feedback_meta()
            if kb_hits and self.extension_center is not None:
                messages = attach_search_context(
                    messages, self.extension_center.build_kb_context(kb_hits, start_index=1)
                )
                self._pending_sources = self._kb_pseudo_sources(kb_hits)
                self.web_status_lbl.setText("联网搜索无结果，先用本地知识库；不得编造事实")
                if error:
                    self.web_status_lbl.setText("联网搜索失败，先用本地知识库；不得编造事实")
            elif error:
                self.web_status_lbl.setText("联网搜索失败；回答不得编造具体事实")
            else:
                self.web_status_lbl.setText("联网搜索无结果；回答不得编造具体事实")
            # 没有联网资料时也要明确禁止模型退回记忆补人物/学校/年份/职务。
            messages = attach_search_context(messages, build_search_failure_context(error))
        apply_action_template(messages, action, s.system_prompt)
        self._start_generation(messages)

    def _model_is_reasoning(self) -> bool:
        return bool(self._request_model_is_reasoning)

    def _start_generation(self, messages: list) -> None:
        s = self._get_request_session()
        if not s:
            self._finish_without_answer()
            return
        messages = self._inject_runtime_context(messages)
        if self._request_deep_think and not self._model_is_reasoning():
            self._begin_thought_then_answer(messages)
        else:
            self._launch_answer(messages, append_placeholder=True)

    def _launch_answer(self, messages: list, append_placeholder: bool) -> None:
        s = self._get_request_session()
        if not s:
            self._finish_without_answer()
            return
        url = self._request_endpoint_url
        payload = {
            "model": self._request_model_name or "local",
            "stream": True,
            "temperature": s.params.temperature,
            "top_p": s.params.top_p,
            "top_k": s.params.top_k,
            "repeat_penalty": s.params.repeat_penalty,
            "max_tokens": s.params.max_tokens,
            "messages": messages,
        }
        if append_placeholder:
            s.messages.append(ChatMessage(role="assistant", content=""))
            self._generation_started_at = time.time()
        self.send_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.save_sessions()
        # 深思考阶段刚结束时界面还在静态“正在思考”，不要在这里重复整页渲染；
        # 首个正文 token 会建立定位符并顺带把思考内容显示出来。
        if append_placeholder:
            self._render_if_target_visible()
        self._tps_chunks = 0
        self._tps_window_start = time.monotonic()

        self._worker = _SseChatWorker(url, self._request_api_key, payload)
        token = self._request_token
        self._worker.token_sig.connect(lambda tok, t=token: self._on_token(tok, t))
        self._worker.reasoning_sig.connect(
            lambda tok, t=token: self._on_reasoning_token(tok, t)
        )
        self._worker.done_sig.connect(lambda full, t=token: self._on_done(full, t))
        self._worker.error_sig.connect(lambda err, t=token: self._on_error(err, t))
        self._worker.start()

    def _begin_thought_then_answer(self, messages: list) -> None:
        s = self._get_request_session()
        if not s:
            self._finish_without_answer()
            return
        meta = self._pending_feedback_meta or {}
        query = str(meta.get("query") or self._pending_query)
        action = str(meta.get("action") or "qa")
        need_search = bool(meta.get("need_search"))
        casual = bool(meta.get("casual"))
        reason = str(meta.get("reason") or "")
        history_msgs = [
            m for m in s.messages[:-1] if m.role in ("user", "assistant") and m.content.strip()
        ][-4:]
        history_text = "\n".join(
            f"{'用户' if m.role == 'user' else '助手'}：{m.content.strip()[:180]}"
            for m in history_msgs
        )
        thought_messages = build_thought_messages(
            query, action, need_search, casual, reason, history_text
        )
        thought_messages = self._inject_runtime_context(thought_messages)

        s.messages.append(ChatMessage(role="assistant", content=""))
        self._generation_started_at = time.time()
        self._pending_answer_messages = messages
        self._cancel_after_thought = False
        self.send_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.save_sessions()
        self._render_if_target_visible()

        payload = {
            "model": self._request_model_name or "local",
            "stream": True,
            "temperature": min(0.5, s.params.temperature),
            "top_p": s.params.top_p,
            "top_k": s.params.top_k,
            "repeat_penalty": s.params.repeat_penalty,
            "max_tokens": min(256, max(64, s.params.max_tokens)),
            "messages": thought_messages,
        }
        self._thought_worker = _SseChatWorker(self._request_endpoint_url, self._request_api_key, payload)
        token = self._request_token
        self._thought_worker.token_sig.connect(lambda tok, t=token: self._on_thought_token(tok, t))
        self._thought_worker.reasoning_sig.connect(
            lambda tok, t=token: self._on_thought_token(tok, t)
        )
        self._thought_worker.done_sig.connect(lambda full, t=token: self._on_thought_done(full, t))
        self._thought_worker.error_sig.connect(lambda err, t=token: self._on_thought_error(err, t))
        self._thought_worker.start()

    def _on_thought_token(self, tok: str, token: Optional[int] = None) -> None:
        if token is not None and token != self._request_token:
            return
        s = self._get_request_session()
        if s and s.messages and tok:
            s.messages[-1].reasoning += tok
            # 思考阶段只显示静态“正在思考”；完成后再一次性渲染，避免高频重排。


    def _on_thought_done(self, _full: str, token: Optional[int] = None) -> None:
        if token is not None and token != self._request_token:
            return
        s = self._get_request_session()
        cancel = self._cancel_after_thought
        self._cancel_after_thought = False
        if s and s.messages:
            msg = s.messages[-1]
            reasoning_text = msg.reasoning.strip()
            for prefix in ("思考：", "思考:", "思考过程：", "思考过程:", "Thinking:", "Thinking："):
                if reasoning_text.startswith(prefix):
                    reasoning_text = reasoning_text[len(prefix) :].strip()
                    break
            msg.reasoning = reasoning_text
            if msg.reasoning:
                msg.reasoning_seconds = max(0.1, time.time() - self._generation_started_at)
        messages = self._pending_answer_messages
        self._pending_answer_messages = None
        if cancel:
            if s and s.messages:
                if not s.messages[-1].content:
                    s.messages[-1].content = "（已停止，未生成正式回答）"
                self._render_if_target_visible()
                self.save_sessions()
            self._finish_without_answer()
            return
        if messages:
            self._launch_answer(messages, append_placeholder=False)
        else:
            if s:
                self._render_if_target_visible()
            self._finish_without_answer()

    def _on_thought_error(self, _err: str, token: Optional[int] = None) -> None:
        # 思考阶段失败不阻塞正式回答；服务器不可用时正式回答会再报错
        self._on_thought_done("", token)

    def _on_reasoning_token(self, tok: str, token: Optional[int] = None) -> None:
        if token is not None and token != self._request_token:
            return
        s = self._get_request_session()
        if s and s.messages and tok:
            s.messages[-1].reasoning += tok
            # 与思考阶段相同：不逐 token 重绘，正文到达后首次整页渲染时一并显示。

    def _on_token(self, tok: str, token: Optional[int] = None) -> None:
        if token is not None and token != self._request_token:
            return
        s = self._get_request_session()
        if s and s.messages:
            msg = s.messages[-1]
            before_len = len(msg.content)
            if tok and msg.reasoning and msg.reasoning_seconds <= 0:
                msg.reasoning_seconds = max(0.1, time.time() - self._generation_started_at)
            msg.content += tok
            if tok:
                self._thinking_timer.stop()
                self._tps_chunks += 1
                elapsed = time.monotonic() - self._tps_window_start
                if elapsed >= 1.0:
                    self.token_speed_sig.emit(self._tps_chunks / elapsed)
                    self._tps_chunks = 0
                    self._tps_window_start = time.monotonic()
            if tok and self.current_session_id == self._request_session_id:
                follow = bool(getattr(self, "_chat_stick_bottom", True))
                if self._stream_rendered_len == before_len and before_len > 0:
                    if self._append_live_token(tok):
                        self._stream_rendered_len = len(msg.content)
                        if follow:
                            self._scroll_chat_to_bottom()
                            self._schedule_chat_scroll_to_bottom()
                    else:
                        self._render_chat()
                else:
                    # 首个正文 token（或视图曾被切走/重建）：整页渲染一次，建立定位符。
                    self._render_chat()

    def _on_done(self, _full: str, token: Optional[int] = None) -> None:
        if token is not None and token != self._request_token:
            return
        s = self._get_request_session()
        auto_kind = self._pending_auto_file_kind
        self._pending_auto_file_kind = ""
        self._request_in_flight = False
        self._thinking_timer.stop()
        self._pending_answer_messages = None
        if s and s.messages:
            msg = s.messages[-1]
            if msg.reasoning and msg.reasoning_seconds <= 0:
                msg.reasoning_seconds = max(0.1, time.time() - self._generation_started_at)
            if not msg.content.strip():
                if msg.reasoning.strip():
                    msg.content = "（思考内容到达最大长度，未生成正式回答；可以把“最大长度”调大后重试。）"
                else:
                    msg.content = "（模型没有返回内容，请重试或检查模型服务。）"
            # 个别模型不遵守“只输出思考”，把最终回答也写进思考里，避免同一段显示两遍
            if msg.reasoning.strip() and msg.reasoning.strip() == msg.content.strip():
                msg.reasoning = ""
                msg.reasoning_seconds = 0.0
            if msg.content.strip() and self._looks_like_agent_failure(msg.content):
                # 模型把 JSON/tool_call 当正文返回：只提取可交付正文，不把协议文本留给用户/文件。
                extracted = extract_deliverable_text(msg.content)
                if extracted and not self._looks_like_agent_failure(extracted):
                    msg.content = extracted
                self._diag_json_leaked = True
            # 把主题混入情况记进诊断事件（旧主题命中来自统一的 validate_final_answer）。
            try:
                _diag_validation = validate_final_answer(msg.content, scope=self._request_scope)
                self._diag_old_topic_hit = _diag_validation.forbidden_topic_hit or ""
            except Exception:
                self._diag_old_topic_hit = ""
            metrics = dict(getattr(self._worker, "metrics", {}) or {})
            msg.metrics = metrics
            if metrics:
                self.infer_metrics_lbl.setText("本轮推理：" + format_inference_metrics(metrics))
                self.inference_metrics_sig.emit(metrics)
                try:
                    tps = float(metrics.get("tokens_per_second") or 0.0)
                    if tps > 0:
                        self.token_speed_sig.emit(tps)
                except Exception:
                    pass
            else:
                self.infer_metrics_lbl.setText("本轮推理：服务端未返回统计信息")
            if self._pending_sources:
                used = answer_uses_search_results(msg.content, self._pending_sources)
                web_sources = [
                    r for r in self._pending_sources if not r.title.startswith("本地知识库：")
                ]
                # 检索到的来源始终展示，方便用户核对；即使模型没采用也显示，
                # 同时用 warning 明确告诉用户这不是已核验的联网答案。
                msg.sources = [
                    {"title": r.title, "url": r.url, "snippet": r.snippet}
                    for r in self._pending_sources
                ]
                if used:
                    self.web_status_lbl.setText(f"回答完成（含 {len(self._pending_sources)} 条来源）")
                    if self._web_search_attempted and not web_sources:
                        msg.warning = "本轮联网搜索没有找到可用结果，以上内容未经过联网资料验证，请谨慎参考。"
                else:
                    self.web_status_lbl.setText("回答未采用检索资料，请点开来源核对")
                    if web_sources or self._web_search_attempted:
                        msg.warning = (
                            "本轮检索结果未被回答采用，内容可能来自模型记忆；"
                            "请点开来源核对，必要时换用更可靠的模型。"
                        )
                    else:
                        msg.warning = "本地参考资料未被回答采用，回答可能不准确。"
            elif self._web_search_attempted:
                msg.warning = "本轮联网搜索没有可用结果，回答未经过联网资料验证，请谨慎参考。"
            if self._pending_feedback_meta:
                msg.feedback = dict(self._pending_feedback_meta)
            self.save_sessions()
            self._render_if_target_visible()
            if auto_kind and msg.content.strip():
                scope = self._pending_export_scope or self._request_scope
                self._auto_export_message(msg, auto_kind, scope=scope)
        self._pending_export_scope = None
        self._diag_stop_reason = "completed"
        self._finish_without_answer()

    def _on_error(self, err: str, token: Optional[int] = None) -> None:
        if token is not None and token != self._request_token:
            return
        self._diag_error = str(err or "")
        self._diag_stop_reason = "error"
        self._pending_auto_file_kind = ""
        self._pending_export_scope = None
        s = self._get_request_session()
        if s and s.messages:
            last = s.messages[-1]
            if (
                last.role == "assistant"
                and not last.content.strip()
                and not last.reasoning.strip()
                and not last.sources
            ):
                s.messages.pop()
            self.save_sessions()
            self._render_if_target_visible()
        self.web_status_lbl.setText("")
        self.infer_metrics_lbl.setText("本轮推理：请求失败，未获取统计")
        self._finish_without_answer()
        QMessageBox.warning(
            self,
            "无法连接本地推理服务",
            f"请求失败：{err}\n\n请先在「本地模型库」页面启动一个本地模型推理服务，或确认上方 OpenAI 接口地址与端口正确。",
        )

    def _on_stop(self) -> None:
        """立即停止当前请求（分类、联网搜索、思考、生成任一阶段都可停）。"""
        if getattr(self, "_diag", None) is not None:
            self._diag_stop_reason = "stopped"
        worker = getattr(self, "_collab_worker", None)
        if worker is not None and worker.isRunning():
            self._pending_auto_file_kind = ""
            self._pending_export_scope = None
            target_id = self._request_session_id
            worker.abort()
            self._collab_token += 1
            placeholder = self._collab_placeholder
            if placeholder is not None:
                placeholder.content = (placeholder.content or "").rstrip() + "\n\n（已手动停止）"
            self._retired_workers.append(worker)
            self._collab_worker = None
            self._collab_placeholder = None
            self._finish_without_answer()
            if self.current_session_id == target_id:
                self._render_chat()
            self.save_sessions()
            self.web_status_lbl.setText(f"已停止{self._active_agent_mode_label}")
            self.infer_metrics_lbl.setText(f"{self._active_agent_mode_label}：已停止")
            return
        if not self._is_busy():
            return
        self._pending_auto_file_kind = ""
        self._pending_export_scope = None
        target_id = self._request_session_id
        s = self._get_request_session()
        if s and s.messages:
            last = s.messages[-1]
            if last.role == "assistant":
                if not last.content.strip() and not last.reasoning.strip() and not last.sources:
                    s.messages.pop()
                elif not last.content.strip() and last.reasoning.strip():
                    last.content = "（已停止，未生成正式回答）"
        # 先让 token 失效，旧线程稍后送到的数据全部丢弃，避免写入下一次请求
        self._request_token += 1
        self._request_in_flight = False
        self._cancel_after_thought = False
        self._pending_answer_messages = None
        self._retire_current_workers()
        if self.current_session_id == target_id:
            self._render_chat()
        if s is not None:
            self.save_sessions()
        self._finish_without_answer()
        self.web_status_lbl.setText("已停止生成")
        self.infer_metrics_lbl.setText("本轮推理：已停止，未获取统计")

    def _save_assistant_message(self, msg: object) -> None:
        content = str(getattr(msg, "content", "") or "").strip()
        if not content:
            QMessageBox.information(self, "没有可保存的回答", "这条回答还是空的。")
            return
        dlg = QDialog(self)
        dlg.setWindowTitle("把这条回答生成文件")
        fit_dialog(dlg, 470, 270)
        layout = QVBoxLayout(dlg)
        intro = QLabel("选择生成哪种文件。文件会保存到 PerchLM 的导出目录，可在弹窗里直接打开。")
        intro.setWordWrap(True)
        layout.addWidget(intro)
        choices = [
            ("Word 报告（.docx）", "docx", "适合报告、总结、方案；标题/要点会自动排版"),
            ("PPT 演示（.pptx）", "pptx", "按 Markdown 标题分页，自动生成深色主题幻灯片"),
            ("Markdown（.md）", "md", "便于继续编辑或复制到其他工具"),
            ("纯文本（.txt）", "txt", "无格式文本"),
        ]
        chosen = {"kind": ""}
        for label, kind, tip in choices:
            btn = QPushButton(label)
            btn.setToolTip(tip)
            btn.setMinimumHeight(34)
            btn.clicked.connect(lambda _checked=False, k=kind: (chosen.__setitem__("kind", k), dlg.accept()))
            layout.addWidget(btn)
        note = QLabel(
            "PPT 提示：回答里用“## 第1页：标题 / - 要点”这样的 Markdown 会分页更准确；"
            "普通长段落也会自动拆成多页。"
        )
        note.setWordWrap(True)
        note.setObjectName("Faint")
        layout.addWidget(note)
        cancel = QPushButton("取消")
        cancel.clicked.connect(dlg.reject)
        layout.addWidget(cancel)
        if dlg.exec() != QDialog.DialogCode.Accepted or not chosen["kind"]:
            return
        self._generate_file_from_message(msg, chosen["kind"])

    def _generate_file_from_message(self, msg: object, kind: str) -> None:
        raw = self._answer_body_for_export(str(getattr(msg, "content", "") or ""))
        content = extract_deliverable_text(raw)
        if not content or self._looks_like_agent_failure(content):
            QMessageBox.information(
                self,
                "这条回答是错误信息",
                "这条回答是模型调用失败或只有协议文本，没有可交付正文，不生成文件。请重试或缩短上下文后再试。",
            )
            return
        current = self._get_session()
        is_latest = bool(current and current.messages and current.messages[-1] is msg)
        scope = (self._pending_export_scope or self._request_scope) if is_latest else None
        validation = validate_final_answer(content, scope=scope)
        if not validation.ok:
            QMessageBox.warning(
                self,
                "回答未通过文件验收",
                "这条回答未通过文件生成前验收，不生成文件：\n" + validation.message,
            )
            return
        sources = list(getattr(msg, "sources", None) or [])
        session_title = (current.title if current is not None else "").strip()
        try:
            path = generate_document(
                content,
                kind,
                title=session_title if session_title and session_title not in {"新对话", "默认对话"} else "",
                sources=sources,
                expected_topic=scope.topic if scope is not None else "",
                forbidden_topics=list(scope.forbidden_topics) if scope is not None else [],
                min_chars=scope.min_chars if scope is not None else 0,
            )
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "生成文件失败", str(exc))
            return
        self._offer_generated_file(path)

    @staticmethod
    def _auto_file_format_note(kind: str) -> str:
        if kind == "pptx":
            return (
                "【输出格式要求】请用 Markdown 幻灯片大纲输出：第一页用“# 标题”，"
                "之后每页用“## 第N页：页标题”，每页 3-6 条短要点，用“- ”开头；"
                "不要输出代码块或额外解释。回答完成后会自动生成 .pptx 文件。"
            )
        if kind == "docx":
            return (
                "【输出格式要求】请用 Markdown 写一份完整、可直接交付的报告："
                "使用“# 标题”“## 小标题”和“- 要点”，必要时用编号列表；"
                "不要输出代码块或额外说明。回答完成后会自动生成 .docx 文件。"
            )
        return ""

    @classmethod
    def _resolve_file_kind(cls, choice: str, text: str) -> str:
        if choice == "auto":
            return cls._infer_file_kind_from_text(text)
        return choice

    @staticmethod
    def _infer_file_kind_from_text(text: str) -> str:
        """根据用户句子自动识别要不要生成 Word/PPT（文件输出默认“自动识别”）。"""
        value = text or ""
        if re.search(r"(?i)(\.pptx|(?<![a-z])ppt(?![a-z])|幻灯片|演示文稿|课件)", value):
            return "pptx"
        if re.search(
            r"(?i)(\.docx|(?<![a-z])word(?![a-z])|(?<![a-z])doc(?![a-z])|文档|报告|报表|总结|方案|文章|作文|论文|综述)",
            value,
        ):
            return "docx"
        return ""

    @staticmethod
    def _answer_body_for_export(content: str) -> str:
        text = (content or "").strip()
        marker = "══════ 最终回答（主模型）══════"
        if marker in text:
            text = text.split(marker, 1)[1].strip()
            if "\n结束原因：" in text:
                text = text.split("\n结束原因：", 1)[0].strip()
        return text

    @staticmethod
    def _looks_like_agent_failure(content: str) -> bool:
        raw = (content or "").strip()
        if not raw:
            return True
        if raw.startswith("长文工作流未通过验收") or raw.startswith("文件生成前验收失败") or raw.startswith("生成文件验收失败"):
            return True
        head = raw[:500]
        if head.startswith("{") or head.startswith("[") or any(k in head for k in ('"tool_call"', '"thought"')):
            # JSON 里有可交付正文（content）时允许提取；只有 thought/tool_call 才判失败。
            extracted = extract_deliverable_text(raw)
            if not extracted:
                return True
            return looks_like_invalid_final(extracted)
        return looks_like_invalid_final(raw)

    def _auto_export_message(self, msg: object, kind: str, scope: Optional[RequestScope] = None) -> None:
        def _diag_export(ok: bool, **fields: object) -> None:
            self._diag_record("export", ok=ok, kind=kind, **fields)

        raw = self._answer_body_for_export(str(getattr(msg, "content", "") or ""))
        content = extract_deliverable_text(raw)
        if not content:
            self.web_status_lbl.setText("本轮回答没有可交付正文，未自动生成文件。")
            _diag_export(False, error="没有可交付正文")
            return
        if self._looks_like_agent_failure(content):
            self.web_status_lbl.setText("本轮智能体调用失败或回答格式无效，未自动生成文件。请重试或缩短上下文。")
            _diag_export(False, error="回答格式无效")
            return
        active_scope = scope if scope is not None else (self._pending_export_scope or self._request_scope)
        validation = validate_final_answer(content, scope=active_scope)
        if not validation.ok:
            self.web_status_lbl.setText("本轮回答未通过验收，未自动生成文件：" + validation.message[:120])
            _diag_export(False, error=validation.message[:200])
            return
        sources = list(getattr(msg, "sources", None) or [])
        current = self._get_session()
        session_title = (current.title if current is not None else "").strip()
        try:
            path = generate_document(
                content,
                kind,
                title=session_title if session_title and session_title not in {"新对话", "默认对话"} else "",
                sources=sources,
                expected_topic=active_scope.topic if active_scope is not None else "",
                forbidden_topics=list(active_scope.forbidden_topics) if active_scope is not None else [],
                min_chars=active_scope.min_chars if active_scope is not None else 0,
            )
        except Exception as exc:  # noqa: BLE001
            self.web_status_lbl.setText("自动生成文件未通过验收：" + str(exc)[:140])
            _diag_export(False, error=str(exc)[:200])
            return
        _diag_export(True, path=str(path))
        try:
            # 自动导出成功后写回【已生成文件】标记：对话区 Kit 文件卡只认这个标记（真实路径）。
            # 没这一步就只剩旧的 QMessageBox，消息区没有文件卡。
            old = str(getattr(msg, "content", "") or "")
            if "【已生成文件】" not in old:
                msg.content = old.rstrip() + f"\n\n【已生成文件】{path}"
                self.save_sessions()
                self._render_chat()
        except Exception:
            pass
        self._offer_generated_file(path)

    def _offer_generated_file(self, path: Path) -> None:
        self.web_status_lbl.setText(f"已生成文件：{path.name}")
        box = QMessageBox(self)
        box.setWindowTitle("文件已生成")
        box.setIcon(QMessageBox.Icon.Information)
        box.setText("已经生成文件：")
        box.setInformativeText(str(path))
        open_btn = box.addButton("打开文件", QMessageBox.ButtonRole.AcceptRole)
        folder_btn = box.addButton("打开文件夹", QMessageBox.ButtonRole.ActionRole)
        box.addButton("关闭", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is open_btn:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        elif box.clickedButton() is folder_btn:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent)))

    def _export_session(self, fmt: str) -> None:
        s = self._get_session()
        if not s:
            return
        ext = "md" if fmt == "md" else "txt"
        path, _ = QFileDialog.getSaveFileName(self, "导出对话记录", f"{s.title}.{ext}", f"*.{ext}")
        if path:
            content = s.export_markdown() if fmt == "md" else s.export_txt()
            Path(path).write_text(content, encoding="utf-8")
            QMessageBox.information(self, "导出成功", f"对话记录（含时间与参数快照）已保存至：\n{path}")

    def _on_check_dual_capacity(self) -> None:
        profile = self.get_profile()
        if not profile:
            return
        alerts = self.hw_engine.check_dual_model_capacity(profile, model_a_load_gb=4.8, model_b_load_gb=4.8)
        if not alerts:
            QMessageBox.information(self, "硬件双载校验通过", "当前显存与内存可承载双 7B Q4 模型并排运行。")
        else:
            msg = "\n\n".join(f"【{a.title}】\n{a.message}\n建议：{a.suggestion}" for a in alerts)
            QMessageBox.warning(self, "硬件双载风险预警", msg)

    def _arena_any_running(self) -> bool:
        for attr in (
            "_arena_left_worker",
            "_arena_right_worker",
            "_arena_second_worker",
            "_arena_search_worker",
        ):
            worker = getattr(self, attr, None)
            if worker is not None and hasattr(worker, "isRunning") and worker.isRunning():
                return True
        return False

    def _on_send_arena(self) -> None:
        if self._arena_any_running():
            self.arena_status_lbl.setText("上一轮对比还在运行，请等它完成或点停止后再发。")
            return
        q = self.arena_input.text().strip()
        if not q:
            return
        left = self.endpoint_in.text().strip().rstrip("/")
        if not left:
            QMessageBox.information(
                self,
                "还没有主模型",
                "请先在本地模型库或对话页启动一个本地模型，再进行双模型对比。",
            )
            return
        self.left_out.clear()
        self.right_out.clear()
        self._arena_pending_query = q
        self._arena_left_endpoint = left
        self._arena_left_key = self.api_key
        self._arena_source_urls = []
        path = str(self.arena_right_model_cb.currentData() or "")
        if path:
            if not Path(path).is_file():
                QMessageBox.warning(self, "子模型不存在", f"找不到右侧子模型文件：\n{path}")
                return
            self.arena_status_lbl.setText("正在启动右侧本地模型（CPU，2048 上下文）...")
            self.left_out.setPlainText("正在等待右侧模型启动...")
            self.right_out.setPlainText("正在启动右侧模型...")
            worker = _ArenaSecondModelWorker(self.config, path)
            self._arena_second_worker = worker
            worker.ready_sig.connect(self._on_arena_second_ready)
            worker.error_sig.connect(self._on_arena_second_error)
            worker.start()
            return
        self._arena_right_endpoint = self.right_url_in.text().strip().rstrip("/")
        self._arena_right_key = self.api_key
        if not self._arena_right_endpoint:
            QMessageBox.information(self, "没有右侧接口", "请选择右侧本地模型，或填写手动接口地址。")
            return
        self._arena_after_model_ready()

    def _on_arena_second_ready(self, endpoint: str, key: str, server: object) -> None:
        self._arena_second_server = server if isinstance(server, LocalSubagentServer) else None
        self._arena_right_endpoint = str(endpoint or "").strip().rstrip("/")
        self._arena_right_key = str(key or "")
        self._arena_after_model_ready()

    def _on_arena_second_error(self, error: str) -> None:
        self._arena_second_server = None
        self.arena_status_lbl.setText(f"右侧本地模型启动失败：{error}")
        self.left_out.setPlainText("右侧模型启动失败，没有开始对比。")
        self.right_out.setPlainText(str(error or "启动失败"))
        QMessageBox.warning(self, "右侧模型启动失败", str(error or "启动失败"))

    def _arena_after_model_ready(self) -> None:
        q = self._arena_pending_query
        if not q:
            return
        if self.arena_web_search_cb.isChecked():
            query, plan = plan_agent_search(q)
            self._arena_search_plan = plan
            if not query:
                self.arena_status_lbl.setText("检索计划：本地任务/问候，本轮不联网。")
                self._arena_start_models(q, "")
                return
            self.arena_status_lbl.setText(f"正在联网搜索：{query} ...")
            proxy = (
                self.config.global_proxy_url
                if (self.config.global_proxy_enabled and self.config.global_proxy_url)
                else None
            )
            worker = _WebSearchWorker(
                query,
                proxy,
                api_url=self.config.search_api_url,
                api_key=self.config.search_api_key,
            )
            self._arena_search_worker = worker
            worker.done_sig.connect(self._on_arena_search_done)
            worker.start()
            return
        self.arena_status_lbl.setText("联网搜索未开启，直接对比两个本地模型。")
        self._arena_start_models(q, "")

    def _on_arena_search_done(self, query: str, results: list, error: str) -> None:
        plan = self._arena_search_plan
        context = ""
        if error:
            context = build_search_failure_context(error)
            self.arena_status_lbl.setText(f"联网搜索失败：{error}")
            self._arena_source_urls = []
        else:
            filtered = filter_search_results(plan, results) if plan and results else list(results or [])
            if not filtered and results:
                # 与单模型对话一致：严格过滤全空时回退到前 3 条。
                filtered = list(results[:3])
            if filtered:
                enrich_search_results(
                    filtered,
                    proxy_url=(
                        self.config.global_proxy_url
                        if (self.config.global_proxy_enabled and self.config.global_proxy_url)
                        else None
                    ),
                )
                context = build_search_context(self._arena_pending_query, filtered)
                self._arena_source_urls = [str(r.url) for r in filtered]
                titles = "；".join(str(r.title) for r in filtered[:2])
                self.arena_status_lbl.setText(
                    f"已联网搜索：{query}（{len(filtered)} 条） {titles}"
                )
            else:
                context = build_search_failure_context("联网搜索没有找到与问题相关的结果")
                self._arena_source_urls = []
                self.arena_status_lbl.setText(
                    f"联网搜索 {query} 没有找到相关结果；已要求两个模型不得编造。"
                )
        self._arena_start_models(self._arena_pending_query, context)

    def _arena_start_models(self, query: str, context: str) -> None:
        left = self._arena_left_endpoint
        right = self._arena_right_endpoint
        if not (left and right):
            self.arena_status_lbl.setText("模型接口地址不完整，无法开始对比。")
            return
        messages: List[Dict[str, Any]] = [{"role": "user", "content": query}]
        if context:
            messages = attach_search_context(messages, context)
        payload = {"model": "local", "stream": True, "messages": messages}
        self._arena_left_worker = _SseChatWorker(
            left.rstrip("/") + "/chat/completions", self._arena_left_key, payload
        )
        self._arena_right_worker = _SseChatWorker(
            right.rstrip("/") + "/chat/completions", self._arena_right_key, payload
        )
        self._arena_remaining = 2
        self._arena_left_worker.token_sig.connect(lambda t: self.left_out.insertPlainText(t))
        self._arena_right_worker.token_sig.connect(lambda t: self.right_out.insertPlainText(t))
        self._arena_left_worker.done_sig.connect(lambda _full: self._arena_mark_done())
        self._arena_right_worker.done_sig.connect(lambda _full: self._arena_mark_done())
        self._arena_left_worker.error_sig.connect(lambda e: self._on_arena_error("left", e))
        self._arena_right_worker.error_sig.connect(lambda e: self._on_arena_error("right", e))
        self.arena_status_lbl.setText(self.arena_status_lbl.text() + " 两个模型正在生成...")
        self._arena_left_worker.start()
        self._arena_right_worker.start()

    def _on_arena_error(self, side: str, error: str) -> None:
        target = self.left_out if side == "left" else self.right_out
        target.setPlainText(f"[连接失败] {error}")
        self._arena_mark_done()

    def _arena_mark_done(self) -> None:
        self._arena_remaining = max(0, self._arena_remaining - 1)
        if self._arena_remaining > 0:
            return
        if self._arena_second_server is not None:
            try:
                self._arena_second_server.stop()
            except Exception:
                pass
            self._arena_second_server = None
        self.arena_status_lbl.setText(self.arena_status_lbl.text().replace(" 两个模型正在生成...", "") + " 对比完成。")
        for meta_lbl in (getattr(self, "arena_left_meta_lbl", None), getattr(self, "arena_right_meta_lbl", None)):
            if meta_lbl is not None:
                meta_lbl.setText("已完成")

    def _export_arena_comparison(self) -> None:
        """Kit 双模型页眉「导出对比」：把同一问题的两侧回答导出成 Markdown。"""
        question = (self.arena_input.text() or "").strip()
        left = self.left_out.toPlainText().strip()
        right = self.right_out.toPlainText().strip()
        if not (left or right):
            QMessageBox.information(self, "还没有对比结果", "先发一个问题、等两个模型出结果，再导出。")
            return
        default_path = DEFAULT_APP_HOME / "exports" / "双模型对比.md"
        path_str, _selected = QFileDialog.getSaveFileName(
            self, "导出双模型对比", str(default_path), "Markdown (*.md);;文本 (*.txt)"
        )
        if not path_str:
            return
        left_name = getattr(self, "arena_left_title_lbl", None)
        right_name = getattr(self, "arena_right_title_lbl", None)
        target = Path(path_str)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(
                "# 双模型对比\n\n"
                f"## 问题\n\n{question or '（未记录问题）'}\n\n"
                f"## {left_name.text() if left_name is not None else '左侧模型'}\n\n{left or '（无输出）'}\n\n"
                f"## {right_name.text() if right_name is not None else '右侧模型'}\n\n{right or '（无输出）'}\n",
                encoding="utf-8",
            )
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "导出失败", str(exc))
            return
        self.arena_status_lbl.setText(f"对比已导出：{target}")

    def shutdown_arena(self) -> None:
        """关闭窗口时停止正在进行的双模型对比、协作和自动启动的子模型。"""
        for worker in (self._arena_left_worker, self._arena_right_worker):
            if worker is not None and worker.isRunning():
                worker.request_stop()
        collab_worker = getattr(self, "_collab_worker", None)
        if collab_worker is not None and collab_worker.isRunning():
            collab_worker.abort()
            server = getattr(collab_worker, "local_server", None)
            if server is not None:
                try:
                    server.stop()
                except Exception:
                    pass
            try:
                collab_worker.wait(2500)
            except Exception:
                pass
        if self._arena_second_server is not None:
            try:
                self._arena_second_server.stop()
            except Exception:
                pass
            self._arena_second_server = None
