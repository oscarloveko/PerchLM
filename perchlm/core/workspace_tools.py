"""本地项目模式：让本地模型真正读写工作区、生成文件并运行 Python 脚本。

所有文件操作都被限制在用户选定的工作区内。这里不是沙箱级隔离：
模型运行自己的脚本时仍然拥有当前用户的权限，因此项目模式默认让用户明确选择
工作区并勾选开启；不要在没有备份/版本管理的目录里运行不信任的代码。
"""

from __future__ import annotations

import datetime as dt
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from perchlm.core.document_files import generate_document
from perchlm.core.security_policy import safe_subprocess_env, scan_python_source


IGNORED_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".perchlm_backups"}
MAX_READ_BYTES = 240_000
MAX_WRITE_CHARS = 500_000
MAX_RUN_OUTPUT = 6000


def _python_executable() -> str:
    """找到可以运行项目脚本的 Python；PyInstaller 的 sys.executable 是 exe，不能用它。"""
    if not getattr(sys, "frozen", False):
        return sys.executable
    for name in ("python", "python3", "py"):
        found = shutil.which(name)
        if found:
            return found
    return ""


def build_workspace_tools(workspace_dir: str, *, python_scan: bool = True) -> List[Any]:
    """为指定工作区生成 AgentTool 列表；python_scan 对 run_python_file 做静态安全检查。"""
    from perchlm.core.tool_agent import AgentTool

    root = Path(workspace_dir).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    backup_dir = root / ".perchlm_backups"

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
            raise ValueError("只能访问工作区内的文件") from exc
        return target

    def rel(target: Path) -> str:
        try:
            return str(target.relative_to(root)).replace("\\", "/")
        except ValueError:
            return str(target)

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
            if entry.is_dir():
                lines.append(f"[DIR] {rel(entry)}/")
            else:
                try:
                    size = entry.stat().st_size
                except Exception:
                    size = 0
                lines.append(f"[FILE] {rel(entry)} ({size} bytes)")
        if not lines:
            lines.append("（空目录）")
        return {"ok": True, "result": "\n".join(lines)}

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
        content = args.get("content")
        if content is None:
            content = ""
        content = str(content)
        if len(content) > MAX_WRITE_CHARS:
            return {"ok": False, "error": "content 过长（限制 500000 字符）"}
        if target.exists() and target.is_dir():
            return {"ok": False, "error": "目标是目录，不能当文件写入。"}
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists():
                try:
                    backup_dir.mkdir(parents=True, exist_ok=True)
                    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
                    safe = rel(target).replace("/", "__")
                    (backup_dir / f"{safe}.{stamp}.bak").write_bytes(target.read_bytes())
                except Exception:
                    pass
            target.write_text(content, encoding="utf-8", newline="")
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)}
        return {
            "ok": True,
            "result": f"已写入 {rel(target)}（{len(content)} 字符，{target.stat().st_size} bytes）",
        }

    def run_python_handler(args: Dict[str, Any]) -> Dict[str, Any]:
        target = resolve(args.get("path"))
        if not target.exists() or not target.is_file():
            return {"ok": False, "error": f"脚本不存在：{rel(target)}"}
        if target.suffix.lower() != ".py":
            return {"ok": False, "error": "只允许运行工作区里的 .py 脚本。"}
        if python_scan:
            try:
                source = target.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                source = ""
            violations = scan_python_source(source)
            if violations:
                return {
                    "ok": False,
                    "error": "安全策略拒绝运行该脚本：" + "；".join(violations[:3])
                    + "（可在“系统与代理设置”里关闭“工作区 Python 脚本静态安全检查”，但不建议）",
                }
        python = _python_executable()
        if not python:
            return {
                "ok": False,
                "error": "本机没有找到可用的 Python 解释器（需要 python / python3 / py 在 PATH 中）。"
                "可以继续编写文件，但无法运行测试；生成 PPT/Word 不依赖 Python。",
            }
        try:
            completed = subprocess.run(
                [python, str(target)],
                cwd=str(root),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
                # 只传白名单环境变量：不把父进程里的 API Key / 代理密码带给模型生成的脚本。
                env=safe_subprocess_env(os.environ),
            )
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "脚本运行超过 60 秒，已终止。"}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)}
        output = (completed.stdout or "") + (("\n[stderr]\n" + completed.stderr) if completed.stderr else "")
        output = output.strip()
        if len(output) > MAX_RUN_OUTPUT:
            output = output[:MAX_RUN_OUTPUT] + "\n...（输出已截断）"
        if completed.returncode != 0:
            # 退出码非 0 就是失败：交给模型看看错误栈，并明确提示先改脚本再重跑。
            # AgentLoop 对 run_python_file 不做自动重试（脚本可能有副作用，不能盲目跑两次）。
            return {
                "ok": False,
                "error": (
                    f"exit_code={completed.returncode}\n{output or '（无输出）'}\n\n"
                    "[提示] 脚本没有成功运行。请先用 write_file 修改脚本（例如语法错误、多行字符串写法），"
                    "再调用 run_python_file；不要重复运行同一个未修改的脚本。"
                ),
            }
        return {
            "ok": True,
            "result": f"exit_code={completed.returncode}\n{output or '（无输出）'}",
        }

    def make_presentation_handler(args: Dict[str, Any]) -> Dict[str, Any]:
        title = str(args.get("title") or "PerchLM 演示").strip()
        content = str(args.get("content") or "").strip()
        if not content:
            return {"ok": False, "error": "content 不能为空；请给出 Markdown 幻灯片大纲。"}
        explicit_name = bool(str(args.get("filename") or "").strip())
        filename = str(args.get("filename") or "").strip()
        if not filename:
            filename = title
        if filename.lower().endswith(".pptx"):
            filename = filename[:-5]
        try:
            path = generate_document(
                content,
                "pptx",
                title=title,
                output_dir=root,
                filename_stem=filename,
                exact_name=explicit_name,
            )
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)}
        return {
            "ok": True,
            "result": f"已生成 PPT：{rel(path)}（{path.stat().st_size} bytes）。可直接用 PowerPoint/WPS 打开。",
        }

    def make_document_handler(args: Dict[str, Any]) -> Dict[str, Any]:
        kind = str(args.get("kind") or "docx").lower().lstrip(".")
        if kind not in {"docx", "md", "txt"}:
            return {"ok": False, "error": "kind 只能是 docx / md / txt；PPT 请用 make_presentation。"}
        title = str(args.get("title") or "PerchLM 文档").strip()
        content = str(args.get("content") or "").strip()
        if not content:
            return {"ok": False, "error": "content 不能为空。"}
        explicit_name = bool(str(args.get("filename") or "").strip())
        filename = str(args.get("filename") or "").strip() or title
        for ext in (".docx", ".md", ".txt"):
            if filename.lower().endswith(ext):
                filename = filename[: -len(ext)]
                break
        try:
            path = generate_document(
                content,
                kind,
                title=title,
                output_dir=root,
                filename_stem=filename,
                exact_name=explicit_name,
            )
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "result": f"已生成 {kind.upper()}：{rel(path)}（{path.stat().st_size} bytes）。"}

    tools = [
        AgentTool(
            name="list_workspace",
            description="列出本地项目工作区里的文件和目录（路径相对于工作区）。",
            parameters={
                "type": "object",
                "properties": {"path": {"type": "string", "description": "相对目录，默认为工作区根目录"}},
            },
            handler=list_handler,
        ),
        AgentTool(
            name="read_file",
            description="读取工作区内的文本文件（只读，路径必须相对于工作区）。",
            parameters={
                "type": "object",
                "properties": {"path": {"type": "string", "description": "工作区内的文件路径"}},
                "required": ["path"],
            },
            handler=read_handler,
        ),
        AgentTool(
            name="write_file",
            description=(
                "在工作区内新建或覆盖写入一个文本文件。写代码/报告时用这个工具真正创建文件；"
                "不要只在回答里描述代码。覆盖前会自动备份到 .perchlm_backups。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "相对工作区的文件路径，例如 app.py 或 docs/report.md"},
                    "content": {"type": "string", "description": "完整文件内容"},
                },
                "required": ["path", "content"],
            },
            handler=write_handler,
        ),
        AgentTool(
            name="run_python_file",
            description=(
                "运行工作区内的 .py 脚本并返回 stdout/stderr/exit_code，用来测试你刚写的代码。"
                "如果本机没有 Python 解释器会返回说明；生成 PPT/Word 不需要它。"
            ),
            parameters={
                "type": "object",
                "properties": {"path": {"type": "string", "description": "工作区内的 .py 文件路径"}},
                "required": ["path"],
            },
            handler=run_python_handler,
        ),
        AgentTool(
            name="make_presentation",
            description=(
                "根据 Markdown 内容真正生成 .pptx 演示文件到工作区。content 使用："
                "# 标题；## 第1页：页标题；- 要点。也支持普通 Markdown 标题。"
                "用户要求做 PPT 时直接调用这个工具，不要只输出文字。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "演示标题"},
                    "content": {"type": "string", "description": "Markdown 幻灯片大纲/正文"},
                    "filename": {"type": "string", "description": "可选文件名（不需要扩展名）"},
                },
                "required": ["title", "content"],
            },
            handler=make_presentation_handler,
        ),
        AgentTool(
            name="make_document",
            description="根据 Markdown 内容真正生成 .docx / .md / .txt 文档到工作区。用户要求报告/总结时调用。",
            parameters={
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": ["docx", "md", "txt"]},
                    "title": {"type": "string"},
                    "content": {"type": "string", "description": "Markdown 报告正文"},
                    "filename": {"type": "string", "description": "可选文件名（不需要扩展名）"},
                },
                "required": ["title", "content"],
            },
            handler=make_document_handler,
        ),
    ]
    return tools
