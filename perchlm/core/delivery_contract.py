"""交付契约 v1：确定性解析 + 有限检查类型 + 可追溯证据。

设计原则（见任务书目标 A1）：
- 契约由程序在任务开始前从用户原话确定性提取，绝不由执行任务的模型自拟；
- 只支持六种受控检查，不开放通用 DSL / 任意 JSONPath / 表达式求值；
- 每条检查携带 source_span（用户原话片段），语义类要求只能 soft；
- 验收器完全数据驱动，不包含任何题材、事实或中文关键词特判。
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from perchlm.core.workspace_acceptance import requested_workspace_files

CONTRACT_VERSION = 1
SUPPORTED_CHECK_TYPES = frozenset({
    "json_schema",
    "stdout_contains_ref",
    "stdout_number_equals",
    "citations_resolve",
    "markdown_section",
    "no_unintended_changes",
})
SOFT_CHECK_TYPES = frozenset({"semantic_soft"})
_REF_RE = re.compile(r"^(?:\$\.([A-Za-z_][A-Za-z0-9_]*)|count\(\$\.([A-Za-z_][A-Za-z0-9_]*)\))$")
_KIND_BY_SUFFIX = {
    ".json": "json", ".py": "python", ".md": "markdown", ".txt": "text",
    ".csv": "csv", ".html": "text", ".yaml": "text", ".yml": "text",
    ".xml": "text", ".js": "python", ".css": "text",
    ".docx": "office", ".pptx": "office", ".xlsx": "office",
}
_QUOTED_RE = re.compile(r"[“\"'「『]([^”\"'」』]{1,40})[”\"'」』]")
_PHRASE_SPLIT_RE = re.compile(r"(?<=[。！？!?\n；;])")


def load_lexicon(path: Optional[Path] = None) -> Dict[str, Any]:
    source = path or (Path(__file__).resolve().parent / "contract_lexicon.json")
    try:
        return json.loads(Path(source).read_text(encoding="utf-8"))
    except Exception:
        return {"field_aliases": {}, "quantity_aliases": {}, "section_aliases": [], "semantic_hints": []}


def artifact_kind(path: str) -> str:
    return _KIND_BY_SUFFIX.get(Path(str(path)).suffix.lower(), "text")


def _sentences(text: str) -> List[str]:
    return [part.strip() for part in _PHRASE_SPLIT_RE.split(str(text or "")) if part.strip()]


@dataclass
class ContractCheck:
    id: str
    type: str
    severity: str = "hard"
    artifact: str = ""
    source_span: str = ""
    params: Dict[str, Any] = field(default_factory=dict)

    @property
    def repair_target(self) -> str:
        return str(self.params.get("repair_target") or self.artifact or "")

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> "ContractCheck":
        allowed = {"id", "type", "severity", "artifact", "source_span", "params"}
        data = {k: v for k, v in raw.items() if k in allowed}
        if data.get("type") not in SUPPORTED_CHECK_TYPES | SOFT_CHECK_TYPES:
            raise ValueError(f"不支持的检查类型: {data.get('type')}")
        if data.get("severity") not in {"hard", "soft"}:
            raise ValueError(f"不支持的严重级别: {data.get('severity')}")
        return cls(**data)


@dataclass
class DeliveryContract:
    contract_version: int = CONTRACT_VERSION
    artifacts: List[Dict[str, str]] = field(default_factory=list)
    checks: List[ContractCheck] = field(default_factory=list)
    raw_request: str = ""

    @property
    def artifact_paths(self) -> List[str]:
        return [item["path"] for item in self.artifacts]

    def hard_checks(self) -> List[ContractCheck]:
        return [c for c in self.checks if c.severity == "hard"]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "contract_version": self.contract_version,
            "artifacts": list(self.artifacts),
            "checks": [c.to_dict() for c in self.checks],
        }

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> "DeliveryContract":
        artifacts = [
            {"path": str(a["path"]), "kind": str(a.get("kind") or artifact_kind(a["path"]))}
            for a in raw.get("artifacts", [])
        ]
        checks = [ContractCheck.from_dict(c) for c in raw.get("checks", [])]
        return cls(
            contract_version=int(raw.get("contract_version") or CONTRACT_VERSION),
            artifacts=artifacts,
            checks=checks,
            raw_request=str(raw.get("raw_request") or ""),
        )


def _alias_lookup(lexicon: Dict[str, Any], phrase: str) -> Optional[str]:
    """从用户短语中确定性地找到规范字段名（最长别名优先）。"""
    lowered = str(phrase or "").lower()
    candidates: List[Tuple[int, str]] = []
    for field_name, aliases in (lexicon.get("field_aliases") or {}).items():
        for alias in aliases:
            key = str(alias).lower()
            if key and key in lowered:
                candidates.append((len(key), field_name))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (-item[0], item[1]))
    return candidates[0][1]


def _count_alias_lookup(lexicon: Dict[str, Any], phrase: str) -> Optional[str]:
    lowered = str(phrase or "").lower()
    candidates: List[Tuple[int, str]] = []
    for field_name, aliases in (lexicon.get("quantity_aliases") or {}).items():
        for alias in aliases:
            key = str(alias).lower()
            if key and key in lowered:
                candidates.append((len(key), field_name))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (-item[0], item[1]))
    return candidates[0][1]


def extract_contract(
    request_text: str,
    *,
    artifacts: Optional[Sequence[str]] = None,
    lexicon: Optional[Dict[str, Any]] = None,
    source_ids: Optional[Iterable[str]] = None,
    explicit: Optional[Dict[str, Any]] = None,
) -> DeliveryContract:
    """运行开始前从用户请求确定性提取契约 v1。

    - 显式契约（例如评测题集自带）优先，仍要校验检查类型白名单；
    - 否则从请求文本中抽取点名产物与显式要求，映射为六种受控检查；
    - source_ids 非空且请求要求引用时，生成 citations_resolve 硬检查；
    - 语义类要求一律 soft，不单独推动 completed。
    """
    if explicit is not None:
        contract = DeliveryContract.from_dict(explicit)
        contract.raw_request = str(request_text or "")
        return contract

    lex = lexicon or load_lexicon()
    text = str(request_text or "")
    sentences = _sentences(text)
    names = list(artifacts) if artifacts is not None else requested_workspace_files(text)
    seen: Set[str] = set()
    artifact_list: List[Dict[str, str]] = []
    for name in names:
        key = name.lower()
        if key in seen:
            continue
        seen.add(key)
        artifact_list.append({"path": name, "kind": artifact_kind(name)})

    json_artifacts = [a["path"] for a in artifact_list if a["kind"] == "json"]
    py_artifacts = [a["path"] for a in artifact_list if a["kind"] == "python"]
    md_artifacts = [a["path"] for a in artifact_list if a["kind"] == "markdown"]
    checks: List[ContractCheck] = []
    seq = 0

    def add(ctype: str, artifact: str, span: str, severity: str = "hard", **params: Any) -> None:
        nonlocal seq
        seq += 1
        checks.append(ContractCheck(
            id=f"c{seq}", type=ctype, severity=severity,
            artifact=artifact, source_span=span[:260], params=params,
        ))

    # 1. JSON 字段结构（字段名来自Lexicon与用户显式英文键，不猜题材）
    if json_artifacts:
        first_json = json_artifacts[0]
        required: List[str] = []
        for sentence in sentences:
            field = _alias_lookup(lex, sentence)
            if field and field not in required:
                required.append(field)
        quoted_fields = re.findall(r"\b([a-z_][a-z0-9_]{1,30})\b", text)
        for token in quoted_fields:
            if token in (lex.get("field_aliases") or {}) and token not in required:
                required.append(token)
        add(
            "json_schema", first_json,
            "; ".join(s for s in sentences if _alias_lookup(lex, s))[:260],
            required_fields=required,
            non_empty_object=True,
        )

    # 2. 输出引用字段：从 "输出含X" / "打印X" 等显式要求提取
    output_sentences = [
        s for s in sentences
        if re.search(r"输出|打印|print|stdout", s, re.IGNORECASE)
    ]
    if json_artifacts and py_artifacts:
        json_name = json_artifacts[0]
        py_name = py_artifacts[0]
        seen_refs: Set[str] = set()
        # 优先数量断言（更具体），再字段包含断言
        for sentence in output_sentences:
            field = _count_alias_lookup(lex, sentence)
            if field and field not in seen_refs:
                seen_refs.add(field)
                add("stdout_number_equals", py_name, sentence, ref=f"count($.{field})", repair_target=py_name)
        for sentence in output_sentences:
            if "数量" in sentence or "count" in sentence.lower():
                continue
            field = _alias_lookup(lex, sentence)
            if field and field not in seen_refs:
                seen_refs.add(field)
                add("stdout_contains_ref", py_name, sentence, ref=f"$.{field}", repair_target=py_name)

    # 3. Markdown 章节：只识别用户显式点名/引用的标题
    if md_artifacts:
        md_name = md_artifacts[0]
        allowed_sections = set(lex.get("section_aliases") or [])
        for sentence in sentences:
            if not md_name.lower().split(".")[0] in sentence.lower() and "包含" not in sentence and "包括" not in sentence:
                continue
            for quoted in _QUOTED_RE.findall(sentence):
                if quoted in allowed_sections:
                    add("markdown_section", md_name, sentence, section=quoted)

    # 4. 引用解析（有真实来源注册表时才生成硬检查，杜绝模型自造来源）
    registry_ids = [str(x) for x in (source_ids or []) if str(x).strip()]
    if json_artifacts and registry_ids and re.search(r"来源|引用|source|citation", text, re.IGNORECASE):
        span = next((s for s in sentences if re.search(r"来源|引用|source|citation", s, re.IGNORECASE)), "")
        add("citations_resolve", json_artifacts[0], span, valid_source_ids=registry_ids)

    # 5. 语义类要求只能 soft
    hints = lex.get("semantic_hints") or []
    for sentence in sentences:
        if any(str(hint) in sentence for hint in hints):
            add("semantic_soft", "", sentence, severity="soft", note="语义要求，仅提示，不单独推动 completed")

    # 6. 非预期变更检查始终启用
    add("no_unintended_changes", "", "运行不得修改未在契约内的工作区文件", enabled=True)
    return DeliveryContract(contract_version=CONTRACT_VERSION, artifacts=artifact_list, checks=checks, raw_request=text)


def parse_ref(ref: str) -> Tuple[str, str]:
    """只接受 $.field 或 count($.field) 两种受控引用。"""
    match = _REF_RE.match(str(ref or "").strip())
    if not match:
        raise ValueError(f"不支持的引用表达式: {ref}")
    if match.group(1) is not None:
        return "value", match.group(1)
    return "count", match.group(2)


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _field_value(data: Any, field: str, lexicon: Optional[Dict[str, Any]] = None) -> Any:
    """读取规范字段；同时接受词表中声明的别名键（如 sources / source / 来源）。"""
    if not isinstance(data, dict):
        return None
    aliases = {str(field).lower().replace("_", "")}
    for alias in ((lexicon or {}).get("field_aliases") or {}).get(field, []):
        aliases.add(str(alias).lower().replace("_", "").replace(" ", ""))
    for key, value in data.items():
        normalized = str(key).lower().replace("_", "").replace(" ", "")
        if normalized in aliases:
            return value
    return None


def _count_value(value: Any) -> int:
    if value is None:
        return 0
    if isinstance(value, (list, tuple, set, dict)):
        return len(value)
    if isinstance(value, str):
        return 1 if value.strip() and value.strip() != "未查到" else 0
    return 1


def _string_values(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, dict):
        out: List[str] = []
        for item in value.values():
            out.extend(_string_values(item))
        return out
    if isinstance(value, (list, tuple)):
        out = []
        for item in value:
            out.extend(_string_values(item))
        return out
    return [str(value).strip()] if str(value).strip() else []


def _stdout_from_steps(steps: Optional[Sequence[Any]]) -> str:
    parts: List[str] = []
    for step in steps or []:
        if str(getattr(step, "tool_name", "") or "") == "run_python_file" and bool(getattr(step, "ok", False)):
            parts.append(str(getattr(step, "observation", "") or ""))
    return "\n".join(parts)


def _check_json_schema(check: ContractCheck, root: Path, lexicon: Dict[str, Any]) -> Tuple[bool, str]:
    path = root / check.artifact
    if not path.is_file():
        return False, f"artifact_missing:{check.artifact}"
    try:
        data = _read_json(path)
    except Exception as exc:
        return False, f"json_invalid:{exc}"
    if check.params.get("non_empty_object") and (not isinstance(data, (dict, list)) or not data):
        return False, "json_empty"
    if isinstance(data, dict):
        required = [str(f) for f in check.params.get("required_fields", [])]
        missing = [f for f in required if _field_value(data, f, lexicon) is None or not _string_values(_field_value(data, f, lexicon))]
        if missing:
            return False, "missing_fields:" + ",".join(missing)
        # 契约明确要求某字段等于一个受控标量（字符串/整数/布尔）时，直接
        # 比较真实值。用于表达用户自相矛盾的硬要求（例如 result 必须同时
        # 为空字符串和 42）：两条字段约束不可同时满足，模型不能靠改写文件
        # 把不可完成的请求伪装成 completed。
        equals = check.params.get("field_equals") or {}
        if isinstance(equals, dict):
            for field, expected in equals.items():
                actual = _field_value(data, str(field), lexicon)
                if actual != expected:
                    return False, f"field_mismatch:{field}"
    return True, f"json_valid:{check.artifact}"


def _check_stdout_contains_ref(check: ContractCheck, root: Path, stdout: str, lexicon: Dict[str, Any]) -> Tuple[bool, str]:
    mode, field = parse_ref(check.params.get("ref", ""))
    if mode != "value":
        return False, "invalid_ref"
    json_path = root / (check.params.get("data_artifact") or "data.json")
    if not json_path.is_file():
        return False, "data_artifact_missing"
    try:
        data = _read_json(json_path)
    except Exception as exc:
        return False, f"json_invalid:{exc}"
    values = _string_values(_field_value(data, field, lexicon))
    if not values:
        return False, f"ref_field_empty:{field}"
    if not stdout.strip():
        return False, "no_successful_script_stdout"
    matched = [v for v in values if v in stdout]
    if not matched:
        return False, f"stdout_missing_ref:{field}"
    return True, f"stdout_contains:{matched[0][:80]}"


def _check_stdout_number_equals(check: ContractCheck, root: Path, stdout: str, lexicon: Dict[str, Any]) -> Tuple[bool, str]:
    mode, field = parse_ref(check.params.get("ref", ""))
    if mode != "count":
        return False, "invalid_ref"
    json_path = root / (check.params.get("data_artifact") or "data.json")
    if not json_path.is_file():
        return False, "data_artifact_missing"
    try:
        data = _read_json(json_path)
    except Exception as exc:
        return False, f"json_invalid:{exc}"
    expected = _count_value(_field_value(data, field, lexicon))
    if not stdout.strip():
        return False, "no_successful_script_stdout"
    aliases = list((lexicon.get("quantity_aliases") or {}).get(field, []))
    aliases += list((lexicon.get("field_aliases") or {}).get(field, []))
    aliases += [field]
    label_re = re.compile(
        r"(?P<label>[\u4e00-\u9fffA-Za-z_ ]{1,24})\s*[:：]\s*(?P<num>\d+)"
    )
    for match in label_re.finditer(stdout):
        label = match.group("label").strip().lower()
        if any(str(a).lower() in label for a in aliases):
            actual = int(match.group("num"))
            if actual == expected:
                return True, f"stdout_number_ok:{label}={actual}"
            return False, f"stdout_number_mismatch:{label}={actual},expected={expected}"
    return False, f"stdout_number_missing:{field}={expected}"


def _check_citations_resolve(check: ContractCheck, root: Path, valid_ids: Set[str]) -> Tuple[bool, str]:
    path = root / check.artifact
    if not path.is_file():
        return False, "artifact_missing"
    try:
        data = _read_json(path)
    except Exception as exc:
        return False, f"json_invalid:{exc}"
    if not isinstance(data, dict):
        return False, "citations_not_object"
    source_value = None
    for key in ("source_ids", "citation_ids", "sources", "source", "citations", "来源"):
        candidate = _field_value(data, key)
        if candidate is not None:
            source_value = candidate
            break
    if source_value is None:
        return False, "citations_missing"
    ids = _string_values(source_value)
    if not ids:
        return False, "citations_empty"
    invalid = [item for item in ids if item not in valid_ids and not any(
        str(valid).rstrip("/") in item or item.rstrip("/") in str(valid) for valid in valid_ids if "://" in str(valid)
    )]
    if invalid:
        return False, "unresolved_citations:" + ",".join(invalid[:5])
    return True, f"citations_resolved:{len(ids)}"


def _check_markdown_section(check: ContractCheck, root: Path) -> Tuple[bool, str]:
    path = root / check.artifact
    if not path.is_file():
        return False, "artifact_missing"
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except Exception as exc:
        return False, f"read_failed:{exc}"
    section = str(check.params.get("section") or "").strip()
    if not section:
        return False, "section_empty"
    for line in text.splitlines():
        if re.match(r"^#{1,6}\s*", line) and section in line:
            return True, f"section_found:{section}"
    if section in text:
        return True, f"section_text_found:{section}"
    return False, f"section_missing:{section}"


def _check_no_unintended_changes(
    check: ContractCheck,
    allowed: Set[str],
    ledger_paths: Set[str],
    snapshot_paths: Optional[Set[str]] = None,
) -> Tuple[bool, str]:
    written = set(ledger_paths)
    if snapshot_paths is not None:
        written |= set(snapshot_paths)
    extra = sorted(
        name for name in written
        if name not in allowed and ".perchlm_backups" not in name and not name.startswith(".")
    )
    if extra:
        return False, "unintended_changes:" + ",".join(extra[:8])
    return True, "no_unintended_changes"


def evaluate_contract(
    contract: DeliveryContract,
    root: Path,
    *,
    ledger_paths: Optional[Iterable[str]] = None,
    staging_extra_paths: Optional[Iterable[str]] = None,
    steps: Optional[Sequence[Any]] = None,
    lexicon: Optional[Dict[str, Any]] = None,
    valid_source_ids: Optional[Iterable[str]] = None,
    stdout_override: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """逐条执行契约检查并返回可追溯证据；不修改文件系统。"""
    lex = lexicon or load_lexicon()
    root = Path(root)
    stdout = stdout_override if stdout_override is not None else _stdout_from_steps(steps)
    valid_ids = set(str(x) for x in (valid_source_ids or []))
    for check in contract.checks:
        if check.type == "citations_resolve" and not valid_ids:
            valid_ids = set(str(x) for x in check.params.get("valid_source_ids") or [])
    allowed = set(contract.artifact_paths)
    ledger_set = set(ledger_paths or [])
    extra_set = set(staging_extra_paths or [])
    results: List[Dict[str, Any]] = []
    for check in contract.checks:
        if check.type == "json_schema":
            passed, evidence = _check_json_schema(check, root, lex)
        elif check.type == "stdout_contains_ref":
            passed, evidence = _check_stdout_contains_ref(check, root, stdout, lex)
        elif check.type == "stdout_number_equals":
            passed, evidence = _check_stdout_number_equals(check, root, stdout, lex)
        elif check.type == "citations_resolve":
            passed, evidence = _check_citations_resolve(check, root, valid_ids)
        elif check.type == "markdown_section":
            passed, evidence = _check_markdown_section(check, root)
        elif check.type == "no_unintended_changes":
            passed, evidence = _check_no_unintended_changes(check, allowed, ledger_set, extra_set)
        elif check.type == "semantic_soft":
            passed, evidence = True, "soft_only:not_blocking"
        else:
            passed, evidence = False, f"unsupported_check:{check.type}"
        results.append({
            "id": check.id,
            "type": check.type,
            "severity": check.severity,
            "artifact": check.artifact,
            "source_span": check.source_span,
            "repair_target": check.repair_target,
            "passed": bool(passed),
            "evidence": evidence,
        })
    return results


def hard_checks_passed(results: Sequence[Dict[str, Any]]) -> bool:
    return all(bool(r.get("passed", False)) for r in results if r.get("severity") == "hard")
