"""ExecutionPolicy + 能力画像校准（任务书目标 B/C）。

路由优先级：实测能力画像 > 历史成功率（带衰减）> 参数量/上下文；
未知模型默认保守（只在有受支持 recipe 时受限执行，不支持的题明确提示 free）；
升级强模型/云端只做显式建议，绝不自动出网。
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

from perchlm.core.agent_execution import ModelProfile, TaskContext
from perchlm.core.atomic_store import AtomicJsonStore


@dataclass
class ExecutionPolicy:
    max_retries: int = 1
    auto_run_scripts: bool = True
    strictness: str = "hard"  # hard | soft
    timeout_sec: float = 60.0
    require_confirmation: bool = False
    allow_auto_network: bool = False  # 永不自动出网升级模型
    risk_level: str = "low"  # low | medium | high
    capability_tier: str = "unknown"  # strong | capable | limited | unknown
    reason_codes: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class CapabilityProfile:
    """实测能力画像：JSON 遵循、工具调用格式、代码修复各若干微任务。"""

    model_key: str
    json_following: float = 0.0
    tool_format: float = 0.0
    code_repair: float = 0.0
    microtask_count: int = 0
    measured_at: str = ""
    source: str = "calibration"  # calibration | historical | declared

    @property
    def score(self) -> float:
        if self.microtask_count <= 0:
            return 0.0
        return round(
            0.45 * self.json_following + 0.30 * self.tool_format + 0.25 * self.code_repair, 4
        )

    @property
    def tier(self) -> str:
        if self.microtask_count <= 0:
            return "unknown"
        if self.score >= 0.80:
            return "strong"
        if self.score >= 0.55:
            return "capable"
        return "limited"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> "CapabilityProfile":
        allowed = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in raw.items() if k in allowed})


def model_identity_key(
    profile: ModelProfile,
    *,
    model_path: str = "",
    quant: str = "",
    context_size: int = 0,
) -> str:
    """按模型文件哈希 + 量化 + 实际上下文缓存能力画像。"""
    file_hash = ""
    candidate = str(model_path or "")
    if candidate and Path(candidate).is_file():
        try:
            from perchlm.core.model_capabilities import sha256_short

            file_hash = str(sha256_short(candidate))
        except Exception:
            file_hash = hashlib.sha256(candidate.encode("utf-8")).hexdigest()[:16]
    quant = quant or next(
        (token for token in str(model_path).split("/") if token.upper().startswith("Q") and "_K_" in token.upper()),
        "",
    )
    raw = f"{profile.model_name}|{file_hash}|{quant}|{int(context_size or profile.context_length)}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


class CapabilityStore:
    def __init__(self, path: Optional[Path] = None) -> None:
        from perchlm.core.config import DEFAULT_APP_HOME

        self.store = AtomicJsonStore(path or (DEFAULT_APP_HOME / "capability_profiles.json"))

    def get(self, key: str) -> Optional[CapabilityProfile]:
        data = self.store.read() or {}
        item = (data.get("profiles") or {}).get(key)
        return CapabilityProfile.from_dict(item) if isinstance(item, dict) else None

    def put(self, profile: CapabilityProfile) -> None:
        data = self.store.read() or {"schema_version": 1, "profiles": {}}
        data.setdefault("profiles", {})[profile.model_key] = profile.to_dict()
        self.store.write(data)


@dataclass
class HistoricalOutcome:
    recipe: str
    succeeded: bool
    timestamp: float = field(default_factory=time.time)


class HistoricalSuccess:
    """按任务类型统计带时间衰减的成功率（半衰期 14 天）。"""

    HALF_LIFE_SEC = 14 * 86400

    def __init__(self, records: Optional[Sequence[HistoricalOutcome]] = None) -> None:
        self.records: List[HistoricalOutcome] = list(records or [])

    def record(self, recipe: str, succeeded: bool) -> None:
        self.records.append(HistoricalOutcome(recipe=recipe, succeeded=bool(succeeded)))

    def rate(self, recipe: str, *, now: Optional[float] = None) -> float:
        current = time.time() if now is None else now
        weight_sum = 0.0
        success_sum = 0.0
        for item in self.records:
            if item.recipe != recipe:
                continue
            age = max(0.0, current - item.timestamp)
            weight = 0.5 ** (age / self.HALF_LIFE_SEC)
            weight_sum += weight
            if item.succeeded:
                success_sum += weight
        return round(success_sum / weight_sum, 4) if weight_sum else 0.0


def build_policy(
    task: TaskContext,
    *,
    capability: Optional[CapabilityProfile] = None,
    history: Optional[HistoricalSuccess] = None,
    user_override: Optional[Dict[str, Any]] = None,
    strictness: str = "hard",
) -> ExecutionPolicy:
    """由模型实测能力 + 任务风险决定执行策略，用户覆盖优先。"""
    profile = task.model_profile
    reasons: List[str] = []
    tier = capability.tier if capability else "unknown"
    if capability and capability.microtask_count:
        reasons.append(f"capability_measured:{tier}:{capability.score:.2f}")
    elif profile.parameter_billions > 0:
        reasons.append(f"declared_size_only:{profile.parameter_billions:g}B:unverified")
    else:
        reasons.append("unknown_model:conservative")

    risk = "low"
    if task.workspace_dir:
        risk = "medium"
    if task.requires_subagent or any(
        word in task.current_request for word in ("联网", "搜索", "安装", "删除", "发送", "上传")
    ):
        risk = "high"
    reasons.append(f"task_risk:{risk}")

    if tier == "strong":
        max_retries = 0
        auto_run = True
    elif tier in {"capable", "limited"}:
        max_retries = 1
        auto_run = True
    else:
        # 未知模型保守但只在有受支持 recipe 时受限执行；不支持的题由路由层选择 free + 提示。
        max_retries = 1
        auto_run = bool(task.guided_supported)
        reasons.append("unknown_model_no_auto_run_without_supported_recipe" if not auto_run else "unknown_model_restricted")

    policy = ExecutionPolicy(
        max_retries=max_retries,
        auto_run_scripts=auto_run,
        strictness=strictness,
        timeout_sec=60.0,
        require_confirmation=(risk == "high" and tier != "strong"),
        risk_level=risk,
        capability_tier=tier,
        reason_codes=reasons,
    )
    if user_override:
        allowed = set(ExecutionPolicy.__dataclass_fields__)
        for key, value in user_override.items():
            if key in allowed:
                setattr(policy, key, value)
        policy.reason_codes.append("user_override")
    return policy


def upgrade_suggestion(policy: ExecutionPolicy, reason_codes: Sequence[str]) -> str:
    """能力型失败时给出显式建议（不自动出网），并说明会出网哪些数据。"""
    capability_failures = {
        "json_invalid", "script_failed", "stdout_contract_failed", "subagent_required_failed",
    }
    if policy.capability_tier != "limited" and not (set(reason_codes) & capability_failures):
        return ""
    return (
        "建议：可切换到更强本地模型或自行配置云端接口。"
        "若使用云端，当前请求文本、预搜索资料与相关对话上下文会出网；"
        "PerchLM 不会自动联网或自动升级模型。"
    )


CALIBRATION_MICROTASKS = (
    ("json_following", "只输出一个合法 JSON 对象：{\"ok\": true, \"n\": 2}。不要 Markdown。"),
    ("json_following", "只输出 JSON：{\"items\": [1, 2, 3]}。不要解释。"),
    ("tool_format", "输出一行 tool_call：{\"tool\": \"read_file\", \"args\": {\"path\": \"a.json\"}}。"),
    ("tool_format", "输出一行 tool_call：{\"tool\": \"list_workspace\", \"args\": {}}。"),
    ("code_repair", "修正语法错误并只输出 Python 代码：def f(:\n    return 1"),
    ("code_repair", "只输出 Python 代码：print(sum([1, 2, 3]))"),
)


def run_calibration(plain_answer: Any, *, max_tokens: int = 160) -> CapabilityProfile:
    """首次加载后 5 分钟内可执行的小校准（6 个微任务，纯本地调用）。"""
    buckets: Dict[str, List[bool]] = {}
    for kind, prompt in CALIBRATION_MICROTASKS:
        try:
            raw = str(plain_answer(prompt, max_tokens) or "").strip()
        except Exception:
            raw = ""
        ok = False
        if kind == "json_following":
            try:
                import json
                obj = json.loads(raw)
                ok = isinstance(obj, dict) and (obj.get("ok") is True or obj.get("items") == [1, 2, 3])
            except Exception:
                ok = False
        elif kind == "tool_format":
            try:
                import json
                obj = json.loads(raw)
                ok = isinstance(obj, dict) and bool(obj.get("tool")) and isinstance(obj.get("args"), dict)
            except Exception:
                ok = False
        elif kind == "code_repair":
            import ast
            try:
                tree = ast.parse(raw)
                ok = bool(tree.body)
            except Exception:
                ok = False
        buckets.setdefault(kind, []).append(ok)
    total = sum(len(v) for v in buckets.values())
    return CapabilityProfile(
        model_key="",
        json_following=round(sum(buckets.get("json_following", [False])) / max(1, len(buckets.get("json_following", []))), 4),
        tool_format=round(sum(buckets.get("tool_format", [False])) / max(1, len(buckets.get("tool_format", []))), 4),
        code_repair=round(sum(buckets.get("code_repair", [False])) / max(1, len(buckets.get("code_repair", []))), 4),
        microtask_count=total,
        measured_at=dt.datetime.now().isoformat(timespec="seconds"),
        source="calibration",
    )
