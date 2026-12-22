"""结构化运行事件与脱敏诊断包（P1-4）。

每次智能体/长文运行记录一条 JSONL：阶段、停止原因、耗时、工具调用数、
是否使用历史/长期记忆、搜索开关、文件验收结果等；导出诊断包前自动脱敏
API Key、Bearer token 与 Windows 用户目录。
"""

from __future__ import annotations

import datetime as dt
import json
import re
import uuid
import zipfile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from perchlm.core.config import DEFAULT_APP_HOME


_SECRET_PATTERNS = (
    (re.compile(r"(?i)(authorization\s*[:=]\s*bearer\s+)[A-Za-z0-9._\-]+"), r"\1***"),
    (re.compile(r"(?i)(api[_-]?key\s*[:=]\s*)[\"']?[A-Za-z0-9._\-]{6,}[\"']?"), r"\1***"),
    (re.compile(r"\bsk-[A-Za-z0-9]{8,}\b"), "sk-***"),
)
_USER_PATH_RE = re.compile(r"(?i)([A-Z]:\\Users\\)[^\\/:*?\"<>|\r\n]+")


def redact_text(text: str) -> str:
    value = str(text or "")
    for pattern, replacement in _SECRET_PATTERNS:
        value = pattern.sub(replacement, value)
    value = _USER_PATH_RE.sub(r"\1***", value)
    return value


def redact_obj(value: Any) -> Any:
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        return {
            str(k): ("***" if re.search(r"(?i)api[_-]?key|authorization|token|secret", str(k)) else redact_obj(v))
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [redact_obj(item) for item in value]
    return value


def new_run_id() -> str:
    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    return f"run_{stamp}_{uuid.uuid4().hex[:6]}"


class RunRecorder:
    """把一次运行的阶段事件追加到本地 JSONL；写入失败不影响主流程。"""

    def __init__(self, path: Optional[Path] = None, *, run_id: str = "") -> None:
        self.path = Path(path) if path is not None else DEFAULT_APP_HOME / "diagnostics" / "runs.jsonl"
        self.run_id = run_id or new_run_id()

    def record(self, stage: str, **fields: Any) -> Dict[str, Any]:
        event: Dict[str, Any] = {
            "ts": dt.datetime.now().isoformat(timespec="seconds"),
            "run_id": self.run_id,
            "stage": str(stage),
        }
        for key, value in fields.items():
            if value is None:
                continue
            event[str(key)] = redact_obj(value)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(event, ensure_ascii=False, default=str) + "\n")
        except Exception:
            pass
        return event

    def load_recent(self, limit: int = 200) -> List[Dict[str, Any]]:
        if not self.path.exists():
            return []
        try:
            lines = self.path.read_text(encoding="utf-8", errors="ignore").splitlines()[-limit:]
        except Exception:
            return []
        events: List[Dict[str, Any]] = []
        for line in lines:
            try:
                item = json.loads(line)
            except Exception:
                continue
            if isinstance(item, dict):
                events.append(item)
        return events

    def export_bundle(self, output_zip: Path, *, limit: int = 500) -> Path:
        events = [redact_obj(item) for item in self.load_recent(limit=limit)]
        output_zip = Path(output_zip)
        output_zip.parent.mkdir(parents=True, exist_ok=True)
        summary = {
            "exported_at": dt.datetime.now().isoformat(timespec="seconds"),
            "events": len(events),
            "note": "已自动脱敏 API Key / Authorization / Windows 用户名路径；不含模型文件与用户文档。",
        }
        with zipfile.ZipFile(output_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("summary.json", json.dumps(summary, ensure_ascii=False, indent=2))
            zf.writestr(
                "runs.jsonl",
                "\n".join(json.dumps(item, ensure_ascii=False) for item in events) + ("\n" if events else ""),
            )
        return output_zip


def summarize_events(events: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    """给验收/诊断用的轻量统计：运行次数与各停止原因计数。"""
    total = 0
    reasons: Dict[str, int] = {}
    for event in events:
        if str(event.get("stage")) != "finish":
            continue
        total += 1
        reason = str(event.get("stopped_reason") or "unknown")
        reasons[reason] = reasons.get(reason, 0) + 1
    success = reasons.get("completed", 0)
    return {
        "runs": total,
        "completed": success,
        "success_rate": (success / total) if total else 0.0,
        "stopped_reasons": reasons,
    }


def compute_metrics(events: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    """发布评估门用的统计指标（P1-5 回归/评估门）。

    事件字段约定（没有记录的事件不计入对应分母）：
    - finish: stopped_reason / error_text / old_topic_hit / json_leaked / old_requirement_inherited
    - search_result: error（有 error 即失败）
    - export: ok（False = 文件验收失败）
    - runtime: event=restarted / gave_up
    """
    finishes: List[Dict[str, Any]] = []
    searches: List[Dict[str, Any]] = []
    exports: List[Dict[str, Any]] = []
    runtime_events: List[Dict[str, Any]] = []
    for event in events or []:
        stage = str(event.get("stage") or "")
        if stage == "finish":
            finishes.append(event)
        elif stage == "search_result":
            searches.append(event)
        elif stage == "export":
            exports.append(event)
        elif stage == "runtime":
            runtime_events.append(event)

    def count(items: List[Dict[str, Any]], predicate) -> int:
        return sum(1 for item in items if predicate(item))

    def rate(numerator: int, denominator: int) -> float:
        return round(numerator / denominator, 4) if denominator else 0.0

    finish_total = len(finishes)
    completed = count(finishes, lambda e: str(e.get("stopped_reason") or "") == "completed")
    timeout = count(
        finishes,
        lambda e: str(e.get("stopped_reason") or "") in ("timeout", "timed_out")
        or "timeout" in str(e.get("error_text") or "").lower()
        or "超时" in str(e.get("error_text") or ""),
    )
    old_mix = count(finishes, lambda e: bool(e.get("old_topic_hit")))
    json_leak = count(finishes, lambda e: bool(e.get("json_leaked")))
    old_inherit = count(finishes, lambda e: bool(e.get("old_requirement_inherited")))
    search_total = len(searches)
    search_error = count(searches, lambda e: bool(str(e.get("error") or "").strip()))
    export_total = len(exports)
    export_fail = count(exports, lambda e: e.get("ok") is False)
    restarts = count(runtime_events, lambda e: str(e.get("event") or "") == "restarted")
    gave_up = count(runtime_events, lambda e: str(e.get("event") or "") == "gave_up")
    return {
        "runs": finish_total,
        "completed": completed,
        "task_success_rate": rate(completed, finish_total),
        "error_search_rate": rate(search_error, search_total),
        "old_content_mix_rate": rate(old_mix, finish_total),
        "json_leak_rate": rate(json_leak, finish_total),
        "old_requirement_inherit_rate": rate(old_inherit, finish_total),
        "timeout_rate": rate(timeout, finish_total),
        "file_accept_failure_rate": rate(export_fail, export_total),
        "search_attempts": search_total,
        "export_attempts": export_total,
        "runtime_restarts": restarts,
        "runtime_gave_up": gave_up,
        "stopped_reasons": summarize_events(finishes).get("stopped_reasons", {}),
    }


def format_metrics_summary(metrics: Dict[str, Any]) -> str:
    """把 compute_metrics 结果转成一行可读文本（用于诊断包/发布门输出）。"""
    return (
        f"运行 {metrics.get('runs', 0)} 次｜成功率 {metrics.get('task_success_rate', 0.0):.0%}｜"
        f"搜索错误率 {metrics.get('error_search_rate', 0.0):.0%}｜"
        f"旧主题混入率 {metrics.get('old_content_mix_rate', 0.0):.0%}｜"
        f"JSON 泄露率 {metrics.get('json_leak_rate', 0.0):.0%}｜"
        f"旧要求继承率 {metrics.get('old_requirement_inherit_rate', 0.0):.0%}｜"
        f"超时率 {metrics.get('timeout_rate', 0.0):.0%}｜"
        f"文件验收失败率 {metrics.get('file_accept_failure_rate', 0.0):.0%}｜"
        f"运行时重启 {metrics.get('runtime_restarts', 0)} 次"
    )
