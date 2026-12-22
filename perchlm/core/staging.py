"""暂存-提交（Staging）：本轮所有写入先落独立暂存区，验收通过才提交契约内产物。

- incomplete 时正式工作区零修改；半成品留在暂存区供查看/清理；
- 脚本 cwd 在暂存区；脚本自身新增/修改的文件由台账 diff 捕获；
- 提交时仅搬运契约内产物，覆盖前按现有规则备份到 .perchlm_backups。
"""

from __future__ import annotations

import datetime as dt
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set

from perchlm.core.artifact_ledger import ArtifactLedger, relative_name, sha256_file, snapshot_dir
from perchlm.core.document_files import generate_document
from perchlm.core.security_containment import (
    ImportCheck,
    JobObjectGuard,
    check_import_whitelist,
)
from perchlm.core.security_policy import scan_python_source

IGNORED_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".perchlm_backups"}
MAX_READ_BYTES = 240_000
MAX_WRITE_CHARS = 500_000
MAX_RUN_OUTPUT = 6000


def _python_executable() -> str:
    if not getattr(sys, "frozen", False):
        return sys.executable
    for name in ("python", "python3", "py"):
        found = shutil.which(name)
        if found:
            return found
    return ""


class StagingSession:
    def __init__(
        self,
        run_id: str,
        workspace_dir: str,
        *,
        app_home: Optional[Path] = None,
        run_dir: Optional[Path] = None,
        auto_import_whitelist: bool = True,
        require_confirmation: bool = False,
        job_timeout_sec: float = 60.0,
    ) -> None:
        from perchlm.core.config import DEFAULT_APP_HOME

        self.run_id = str(run_id)
        self.workspace = Path(str(workspace_dir or "")).expanduser().resolve()
        self.app_home = Path(app_home) if app_home is not None else DEFAULT_APP_HOME
        self.run_dir = Path(run_dir) if run_dir is not None else (self.app_home / "runs" / self.run_id)
        self.staging = self.run_dir / "staging"
        self.staging.mkdir(parents=True, exist_ok=True)
        self.ledger = ArtifactLedger(self.run_id, self.staging)
        self.auto_import_whitelist = bool(auto_import_whitelist)
        self.require_confirmation = bool(require_confirmation)
        self.job_guard = JobObjectGuard(timeout_sec=job_timeout_sec)
        self.copied_inputs: List[str] = []
        self.input_baseline: Dict[str, tuple] = {}
        self.pending_confirmations: List[Dict[str, Any]] = []
        self._copy_inputs()

    def _copy_inputs(self) -> None:
        """把当前工作区作为只读输入基线复制到暂存区，避免污染用户文件。"""
        if not self.workspace.is_dir():
            return
        for path in sorted(self.workspace.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(self.workspace)
            if any(part in IGNORED_DIRS or part.startswith(".perchlm_") for part in rel.parts):
                continue
            target = self.staging / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                shutil.copy2(path, target)
                self.copied_inputs.append(rel.as_posix())
                self.input_baseline[rel.as_posix()] = (int(target.stat().st_mtime_ns), int(target.stat().st_size), sha256_file(target))
            except OSError:
                continue

    def tools(self) -> List[Any]:
        """返回绑定到暂存区且带台账的工具集。"""
        from perchlm.core.tool_agent import AgentTool

        root = self.staging
        ledger = self.ledger
        session = self

        def resolve(relative: Any, *, allow_root: bool = False) -> Path:
            raw = str(relative or "").strip().replace("\\", "/")
            if not raw:
                if allow_root:
                    return root
                raise ValueError("path 不能为空")
            candidate = Path(raw)
            target = (root / candidate).resolve() if not candidate.is_absolute() else candidate.resolve()
            try:
                target.relative_to(root)
            except ValueError as exc:
                raise ValueError("只能访问暂存区内的文件") from exc
            return target

        def rel(target: Path) -> str:
            return relative_name(root, target)

        def list_handler(args: Dict[str, Any]) -> Dict[str, Any]:
            target = resolve(args.get("path") or ".", allow_root=True)
            if not target.exists():
                return {"ok": False, "error": f"目录不存在：{rel(target)}"}
            if target.is_file():
                return {"ok": True, "result": rel(target)}
            lines: List[str] = []
            try:
                entries = sorted(target.iterdir(), key=lambda p: (p.is_file(), p.name.lower()))
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "error": str(exc)}
            count = 0
            for entry in entries:
                if entry.name in IGNORED_DIRS:
                    continue
                count += 1
                if count > 300:
                    lines.append("...（条目超过 300 个，仅显示前 300 个）")
                    break
                lines.append(("[DIR] " if entry.is_dir() else "[FILE] ") + rel(entry) + ("/" if entry.is_dir() else ""))
            return {"ok": True, "result": "\n".join(lines) or "（空目录）"}

        def read_handler(args: Dict[str, Any]) -> Dict[str, Any]:
            target = resolve(args.get("path"))
            if not target.exists() or not target.is_file():
                return {"ok": False, "error": f"文件不存在：{rel(target)}"}
            try:
                raw = target.read_bytes()[:MAX_READ_BYTES]
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "error": str(exc)}
            if b"\x00" in raw[:2048]:
                return {"ok": False, "error": "这是二进制文件，不能按文本读取。"}
            text = raw.decode("utf-8", errors="replace")
            if target.stat().st_size > MAX_READ_BYTES:
                text += "\n...（文件较大，仅显示前 240000 字节）"
            return {"ok": True, "result": text}

        def write_handler(args: Dict[str, Any]) -> Dict[str, Any]:
            target = resolve(args.get("path"))
            content = str(args.get("content") if args.get("content") is not None else "")
            if len(content) > MAX_WRITE_CHARS:
                return {"ok": False, "error": "content 过长（限制 500000 字符）"}
            if target.exists() and target.is_dir():
                return {"ok": False, "error": "目标是目录，不能当文件写入。"}
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8", newline="")
                ledger.record(target, writer_step=f"write_file#{len(ledger.entries) + 1}")
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "error": str(exc)}
            return {"ok": True, "result": f"已写入 {rel(target)}（{len(content)} 字符，{target.stat().st_size} bytes）"}

        def run_python_handler(args: Dict[str, Any]) -> Dict[str, Any]:
            target = resolve(args.get("path"))
            if not target.is_file() or target.suffix.lower() != ".py":
                return {"ok": False, "error": f"只允许运行暂存区内的 .py 脚本：{rel(target)}"}
            try:
                source = target.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                source = ""
            import_check: ImportCheck = check_import_whitelist(source)
            if session.auto_import_whitelist and not import_check.allowed:
                session.pending_confirmations.append({
                    "path": rel(target), "sha256": import_check.sha256,
                    "violations": import_check.violations,
                    "diff": source[:4000], "type": "script_import_outside_whitelist",
                })
                return {
                    "ok": False,
                    "error": (
                        "安全策略：脚本 import 超出白名单或调用受限内置函数，自动执行已阻止："
                        + "；".join(import_check.violations[:4])
                        + f"（脚本 SHA256={import_check.sha256[:16]}，需用户查看 diff 并确认；"
                        "脚本以当前 Windows 账户权限运行，并非沙箱）"
                    ),
                }
            legacy_violations = scan_python_source(source)
            if legacy_violations:
                return {
                    "ok": False,
                    "error": "安全策略拒绝运行该脚本：" + "；".join(legacy_violations[:3]),
                }
            python = _python_executable()
            if not python:
                return {"ok": False, "error": "本机没有找到可用的 Python 解释器。"}
            before = snapshot_dir(root)
            try:
                completed = session.job_guard.run([python, str(target)], cwd=str(root))
            except subprocess.TimeoutExpired:
                return {"ok": False, "error": f"脚本运行超过 {session.job_guard.timeout_sec:g} 秒，Job Object 已终止。"}
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "error": str(exc)}
            step_name = f"run_python_file#{len(ledger.entries) + 1}"
            written = ledger.record_snapshot_diff(
                before, writer_step=step_name,
                input_hashes={rel(target): import_check.sha256},
            )
            output = (completed.stdout or "")
            if completed.stderr:
                output += "\n[stderr]\n" + completed.stderr
            output = output.strip()
            if len(output) > MAX_RUN_OUTPUT:
                output = output[:MAX_RUN_OUTPUT] + "\n...（输出已截断）"
            suffix = f"\n[台账] 脚本写入 {len(written)} 个文件：" + ",".join(e["path"] for e in written) if written else ""
            if completed.returncode != 0:
                return {
                    "ok": False,
                    "error": f"exit_code={completed.returncode}\n{output or '（无输出）'}{suffix}",
                }
            return {"ok": True, "result": f"exit_code={completed.returncode}\n{output or '（无输出）'}" + suffix}

        def make_presentation_handler(args: Dict[str, Any]) -> Dict[str, Any]:
            title = str(args.get("title") or "PerchLM 演示").strip()
            content = str(args.get("content") or "").strip()
            if not content:
                return {"ok": False, "error": "content 不能为空"}
            explicit_name = bool(str(args.get("filename") or "").strip())
            filename = str(args.get("filename") or title).strip()
            if filename.lower().endswith(".pptx"):
                filename = filename[:-5]
            try:
                path = generate_document(
                    content, "pptx", title=title, output_dir=str(root),
                    filename_stem=filename, exact_name=explicit_name,
                )
                ledger.record(path, writer_step=f"make_presentation#{len(ledger.entries) + 1}")
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "error": str(exc)}
            return {"ok": True, "result": f"已生成 PPT：{rel(path)}（{path.stat().st_size} bytes）"}

        def make_document_handler(args: Dict[str, Any]) -> Dict[str, Any]:
            kind = str(args.get("kind") or "docx").lower().lstrip(".")
            if kind not in {"docx", "md", "txt"}:
                return {"ok": False, "error": "kind 只能是 docx / md / txt"}
            title = str(args.get("title") or "PerchLM 文档").strip()
            content = str(args.get("content") or "").strip()
            if not content:
                return {"ok": False, "error": "content 不能为空"}
            explicit_name = bool(str(args.get("filename") or "").strip())
            filename = str(args.get("filename") or title).strip()
            for ext in (".docx", ".md", ".txt"):
                if filename.lower().endswith(ext):
                    filename = filename[: -len(ext)]
                    break
            try:
                path = generate_document(
                    content, kind, title=title, output_dir=str(root),
                    filename_stem=filename, exact_name=explicit_name,
                )
                ledger.record(path, writer_step=f"make_document#{len(ledger.entries) + 1}")
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "error": str(exc)}
            return {"ok": True, "result": f"已生成 {kind.upper()}：{rel(path)}（{path.stat().st_size} bytes）"}

        return [
            AgentTool("list_workspace", "列出暂存区文件和目录", {"type": "object", "properties": {"path": {"type": "string"}}}, list_handler),
            AgentTool("read_file", "读取暂存区文本文件", {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}, read_handler),
            AgentTool("write_file", "写入暂存区文本文件（验收通过后才会提交到工作区）", {
                "type": "object",
                "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
                "required": ["path", "content"],
            }, write_handler),
            AgentTool("run_python_file", "在暂存区 Job Object 容器内运行 .py 脚本", {
                "type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"],
            }, run_python_handler),
            AgentTool("make_presentation", "在暂存区生成 .pptx", {
                "type": "object", "properties": {"title": {"type": "string"}, "content": {"type": "string"}, "filename": {"type": "string"}}, "required": ["title", "content"],
            }, make_presentation_handler),
            AgentTool("make_document", "在暂存区生成 .docx/.md/.txt", {
                "type": "object", "properties": {"kind": {"type": "string"}, "title": {"type": "string"}, "content": {"type": "string"}, "filename": {"type": "string"}}, "required": ["title", "content"],
            }, make_document_handler),
        ]

    def commit(self, allowed_paths: Iterable[str]) -> Dict[str, Any]:
        """只把契约内产物提交到正式工作区；覆盖前备份。"""
        allowed = {str(p).replace("\\", "/").lstrip("./") for p in allowed_paths}
        committed: List[str] = []
        backed_up: List[str] = []
        skipped: List[str] = []
        if not self.workspace.is_dir():
            self.workspace.mkdir(parents=True, exist_ok=True)
        backup_dir = self.workspace / ".perchlm_backups"
        for name in sorted(allowed):
            src = self.staging / name
            if not src.is_file():
                skipped.append(name)
                continue
            try:
                src.resolve().relative_to(self.staging.resolve())
                target = (self.workspace / name).resolve()
                target.relative_to(self.workspace.resolve())
            except ValueError:
                skipped.append(name)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.is_file():
                try:
                    backup_dir.mkdir(parents=True, exist_ok=True)
                    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
                    safe = name.replace("/", "__")
                    backup = backup_dir / f"{safe}.{stamp}.bak"
                    backup.write_bytes(target.read_bytes())
                    backed_up.append(str(backup.relative_to(self.workspace).as_posix()))
                except Exception:
                    pass
            tmp = target.with_name(target.name + f".perchlm_tmp_{os.getpid()}")
            tmp.write_bytes(src.read_bytes())
            os.replace(tmp, target)
            committed.append(name)
        return {
            "run_id": self.run_id,
            "staging_dir": str(self.staging),
            "committed": committed,
            "backed_up": backed_up,
            "skipped": skipped,
        }

    def staging_extra_paths(self, allowed_paths: Iterable[str]) -> Set[str]:
        """本轮相对输入基线新增/修改、但不在契约白名单内的文件。"""
        allowed = {str(p).replace("\\", "/").lstrip("./") for p in allowed_paths}
        snap = snapshot_dir(self.staging)
        changed = {
            name for name, fp in snap.items()
            if self.input_baseline.get(name, (0, 0, ""))[2] != fp[2]
        }
        return {name for name in changed if name not in allowed}
