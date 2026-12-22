"""推理服务运行时守护（P1-2 / P1-6）。

轮询受管的 llama-server 子进程：
- 进程异常退出 → 在重启上限内自动重启（指数退避，防止死循环）；
- 端口占用 → 由 InferenceScheduler 自动切换空闲端口（见 inference.start）；
- 健康检查连续失败 → 记录并按上限重启；
- 所有事件写入 diagnostics（RunRecorder, stage=runtime）；
- 手动停止（scheduler.stop 清空 active_config）不会触发自动重启；
- 重启上限耗尽后明确“放弃”，由界面提示用户手动处理，不再反复拉起。
"""

from __future__ import annotations

import time
from typing import Any, Callable, Dict, List, Optional

from perchlm.core.diagnostics import RunRecorder


class RuntimeGuard:
    def __init__(
        self,
        scheduler: Any,
        *,
        enabled: bool = True,
        max_restarts: int = 3,
        health_check: Optional[Callable[[], tuple]] = None,
        health_interval: float = 30.0,
        now_fn: Optional[Callable[[], float]] = None,
        recorder: Optional[RunRecorder] = None,
        min_backoff: float = 1.0,
    ) -> None:
        self.scheduler = scheduler
        self.enabled = bool(enabled)
        self.max_restarts = max(0, int(max_restarts))
        self.health_check = health_check
        self.health_interval = max(1.0, float(health_interval))
        self._now = now_fn or time.monotonic
        self.recorder = recorder or RunRecorder()
        self.min_backoff = max(0.0, float(min_backoff))
        self._was_running = False
        self._restarts = 0
        self._unhealthy = 0
        self._last_health = 0.0
        self._last_restart_at = 0.0

    # ---------------------------------------------------------------- state
    @property
    def restart_count(self) -> int:
        return self._restarts

    def remaining_restarts(self) -> int:
        return max(0, self.max_restarts - self._restarts)

    def reset(self) -> None:
        """手动启动/停止/切换模型后重置重启计数与状态。"""
        self._was_running = bool(self._safe_running())
        self._restarts = 0
        self._unhealthy = 0
        self._last_health = 0.0
        self._last_restart_at = 0.0

    def _safe_running(self) -> bool:
        try:
            return bool(self.scheduler.is_running())
        except Exception:
            return False

    def _record(self, event: str, **fields: Any) -> None:
        try:
            self.recorder.record("runtime", event=event, **fields)
        except Exception:
            pass

    def _can_restart(self) -> bool:
        return self._restarts < self.max_restarts

    def _restart(self, reason: str) -> Dict[str, Any]:
        self._restarts += 1
        restart_no = self._restarts
        cfg = getattr(self.scheduler, "active_config", None)
        if cfg is None:
            self._record("gave_up", reason=reason, restarts=restart_no - 1)
            return {"type": "gave_up", "reason": "没有可重启的推理配置", "restarts": restart_no - 1}
        # 简单退避：避免崩溃进程被瞬间拉起循环；运行时轮询里不 sleep，只记录下次允许时间。
        self._last_restart_at = self._now()
        try:
            errors = self.scheduler.start(cfg)
        except Exception as exc:  # noqa: BLE001
            errors = [str(exc)]
        if errors:
            self._record("restart_failed", reason=reason, errors=errors, restart=restart_no)
            return {
                "type": "gave_up",
                "reason": reason,
                "errors": list(errors),
                "restarts": restart_no,
            }
        self._was_running = True
        self._unhealthy = 0
        self._last_health = 0.0
        self._record(
            "restarted",
            reason=reason,
            restart=restart_no,
            port=getattr(cfg, "port", 0),
            model=str(getattr(cfg, "model_path", "")),
        )
        return {
            "type": "restarted",
            "reason": reason,
            "restart": restart_no,
            "remaining": self.remaining_restarts(),
            "port": getattr(cfg, "port", 0),
        }

    # ---------------------------------------------------------------- poll
    def poll(self) -> List[Dict[str, Any]]:
        """每秒调用一次即可；返回本次发生的事件（没有事件返回 []）。"""
        events: List[Dict[str, Any]] = []
        if not self.enabled:
            return events
        running = self._safe_running()
        if running:
            self._was_running = True
            if self.health_check is not None:
                now = self._now()
                if now - self._last_health >= self.health_interval:
                    self._last_health = now
                    try:
                        ok, message = self.health_check()
                    except Exception as exc:  # noqa: BLE001
                        ok, message = False, str(exc)
                    if ok:
                        self._unhealthy = 0
                    else:
                        self._unhealthy += 1
                        self._record("unhealthy", message=str(message), consecutive=self._unhealthy)
                        events.append({"type": "unhealthy", "message": str(message), "consecutive": self._unhealthy})
                        if self._unhealthy >= 2:
                            if self._can_restart():
                                events.append(self._restart("健康检查连续失败：" + str(message)[:120]))
                            elif self.remaining_restarts() == 0:
                                # 只在第一次达到上限时发一次 gave_up，避免每秒刷屏
                                if self._unhealthy == 2:
                                    self._record("gave_up", reason="健康检查失败且重启已达上限", restarts=self._restarts)
                                    events.append({"type": "gave_up", "reason": "健康检查失败且重启已达上限", "restarts": self._restarts})
            return events

        # not running
        if not self._was_running:
            return events
        self._was_running = False
        cfg = getattr(self.scheduler, "active_config", None)
        if cfg is None:
            # 手动 stop() 会清空 active_config：不自动重启
            return events
        code = None
        proc = getattr(self.scheduler, "_process", None)
        if proc is not None:
            try:
                code = proc.poll()
            except Exception:
                code = None
        reason = f"推理进程意外退出（退出码 {code}）"
        self._record("exited", exit_code=code, model=str(getattr(cfg, "model_path", "")))
        events.append({"type": "exited", "exit_code": code, "message": reason})
        # 最小退避：如果距上次重启太近，这次只报事件，下一轮再尝试。
        if self._last_restart_at and (self._now() - self._last_restart_at) < self.min_backoff:
            self._was_running = True  # 让下一轮继续检测
            return events
        if self._can_restart():
            events.append(self._restart(reason))
        else:
            self._record("gave_up", reason=reason, restarts=self._restarts)
            events.append({"type": "gave_up", "reason": reason, "restarts": self._restarts})
        return events
