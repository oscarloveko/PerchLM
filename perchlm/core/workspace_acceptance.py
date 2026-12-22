"""工作区交付验收：用户点名的文件必须本轮真的写入/更新，脚本必须真的成功运行。

背景：主模型在项目模式里可能写完 data.json 就直接回一句“信息一致”并 completed，
但 summarize.py 还是旧文件、README.md 没生成、脚本也没跑。不能只凭模型自报完成。
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any, Dict, List, Sequence, Tuple

_WORKSPACE_EXTENSIONS = (
    "json|md|py|csv|txt|html|xlsx|docx|pptx|png|svg|yaml|yml|xml|js|css"
)
_FILE_RE = re.compile(
    r"(?<![A-Za-z0-9_.-])([A-Za-z0-9_][A-Za-z0-9_.-]*\.(?:" + _WORKSPACE_EXTENSIONS + r"))(?![A-Za-z0-9_])",
    re.IGNORECASE,
)
_URL_RE = re.compile(r"https?://\S+")
_BACKUP_DIR = ".perchlm_backups"


def requested_workspace_files(request_text: str) -> List[str]:
    """从用户请求里提取点名的带扩展名文件（如 data.json / summarize.py / README.md）。"""
    text = _URL_RE.sub(" ", str(request_text or ""))
    found: List[str] = []
    seen = set()
    for match in _FILE_RE.finditer(text):
        name = match.group(1)
        if not re.search(r"[A-Za-z]", name):
            continue
        key = name.lower()
        if key in seen:
            continue
        seen.add(key)
        found.append(name)
    return found


def _fingerprint(path: Path) -> Tuple[int, int, str]:
    stat = path.stat()
    digest = hashlib.sha1()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return (int(stat.st_mtime_ns), int(stat.st_size), digest.hexdigest())


def snapshot_workspace_files(workspace_dir: Any) -> Dict[str, Tuple[int, int, str]]:
    """记录本轮开始前工作区里已有文件的指纹（跳过自动备份目录）。"""
    root = Path(str(workspace_dir or "")).resolve()
    snap: Dict[str, Tuple[int, int, str]] = {}
    if not root.is_dir():
        return snap
    try:
        for path in root.rglob("*"):
            if not path.is_file():
                continue
            rel = path.relative_to(root)
            if _BACKUP_DIR in rel.parts:
                continue
            try:
                snap[rel.as_posix()] = _fingerprint(path)
            except OSError:
                continue
    except OSError:
        pass
    return snap


def evaluate_workspace_deliverables(
    workspace_dir: Any,
    request_text: str,
    before: Dict[str, Tuple[int, int, str]],
    steps: Sequence[Any],
) -> Dict[str, Any]:
    """检查请求里点名的文件是否本轮已创建/更新，.py 是否本轮成功运行过。"""
    root = Path(str(workspace_dir or "")).resolve()
    required = requested_workspace_files(request_text)
    missing: List[str] = []
    unchanged: List[str] = []
    unrun: List[str] = []
    if required:
        before = before or {}
        for name in required:
            target = (root / name).resolve()
            try:
                target.relative_to(root)
            except ValueError:
                missing.append(name)
                continue
            if not target.is_file():
                missing.append(name)
                continue
            old = before.get(name)
            if old is not None:
                try:
                    current = _fingerprint(target)
                except OSError:
                    missing.append(name)
                    continue
                if current == old:
                    unchanged.append(name)
        scripts = [name for name in required if name.lower().endswith(".py")]
        if scripts:
            ran_ok = any(
                str(getattr(step, "tool_name", "") or "") == "run_python_file"
                and bool(getattr(step, "ok", False))
                for step in steps or []
            )
            if not ran_ok:
                unrun = scripts
    parts: List[str] = []
    if missing:
        parts.append("缺少文件：" + "、".join(missing))
    if unchanged:
        parts.append("本轮未更新：" + "、".join(unchanged))
    if unrun:
        parts.append("未成功运行脚本：" + "、".join(unrun))
    return {
        "ok": not parts,
        "required": required,
        "missing": missing,
        "unchanged": unchanged,
        "unrun": unrun,
        "detail": "；".join(parts),
    }


def build_workspace_repair_prompt(check: Dict[str, Any]) -> str:
    """交付检查未通过时，给主模型的补做指令（必须真的用工具写文件/跑脚本）。"""
    detail = str(check.get("detail") or "要求的文件/脚本未完成")
    required = "、".join(check.get("required") or []) or "用户点名的文件"
    return (
        "应用的工作区交付检查发现上一轮没有完成任务。请直接从当前工作区状态继续补齐，"
        "不要再只回答“信息一致”。\n"
        f"检查结果：{detail}\n"
        f"用户点名的交付文件：{required}\n"
        "请自己用 list_workspace / read_file 查看已有文件，再用 write_file 补写缺失或本轮未更新的文件；"
        "需要脚本就用 run_python_file 真正运行并确认 exit_code=0、输出含题目要求的关键内容；"
        "完成后列出创建/更新的文件路径。\n"
        "写文件和运行脚本请由你直接用工具完成，不要再委派给子模型；不要删除用户旧文件。\n"
        "用户原始请求：\n"
        + str(check.get("request") or "")
    )
