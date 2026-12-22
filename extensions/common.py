"""七大扩展能力公共基础：开关、状态、错误码与结构化日志。"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List


class ErrorCode(str, Enum):
    OK = "OK"
    DISABLED = "CAPABILITY_DISABLED"
    KB_EMBEDDER_FALLBACK = "KB_EMBEDDER_FALLBACK"
    KB_OCR_REQUIRED = "KB_OCR_REQUIRED"
    KB_CORRUPTED = "KB_INDEX_CORRUPTED"
    MCP_CONNECT_FAILED = "MCP_CONNECT_FAILED"
    MCP_CONFIRM_DENIED = "MCP_CONFIRM_DENIED"
    MCP_TIMEOUT = "MCP_TIMEOUT"
    AGENT_MAX_STEPS = "AGENT_MAX_STEPS_REACHED"
    AGENT_ABORTED = "AGENT_ABORTED"
    AGENT_MODEL_ERROR = "AGENT_MODEL_ERROR"
    AGENT_REPEATED_CALL = "AGENT_REPEATED_CALL"
    PLUGIN_API_MISMATCH = "PLUGIN_API_VERSION_MISMATCH"
    PLUGIN_PERMISSION_DENIED = "PLUGIN_PERMISSION_DENIED"
    PLUGIN_SIGNATURE_INVALID = "PLUGIN_SIGNATURE_INVALID"
    PLUGIN_RUNTIME_ERROR = "PLUGIN_RUNTIME_ERROR"
    UPDATER_OFFLINE = "UPDATER_OFFLINE_SKIPPED"
    UPDATER_VERIFY_FAILED = "UPDATER_VERIFY_FAILED"
    UPDATER_ROLLBACK = "UPDATER_ROLLED_BACK"


@dataclass
class LogRecord:
    timestamp: float
    module: str
    level: str
    code: ErrorCode
    message: str
    extra: Dict[str, Any] = field(default_factory=dict)


@dataclass
class CapabilityState:
    name: str
    enabled: bool = True
    healthy: bool = True
    degraded: bool = False
    status_text: str = "就绪"
    last_error_code: ErrorCode = ErrorCode.OK
    logs: List[LogRecord] = field(default_factory=list)

    def record(
        self,
        level: str,
        code: ErrorCode,
        message: str,
        **extra: Any,
    ) -> None:
        self.last_error_code = code
        self.logs.append(
            LogRecord(
                timestamp=time.time(),
                module=self.name,
                level=level,
                code=code,
                message=message,
                extra=extra,
            )
        )
        if len(self.logs) > 500:
            self.logs = self.logs[-500:]
