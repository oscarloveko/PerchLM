"""本地项目模式安全策略（P1-6 / P2-10）。

- 工作区 Python 脚本运行前的静态安全检查：拒绝子进程 / 网络 / ctypes /
  eval-exec-动态导入 / 反序列化 / 删除文件 / 注册表 / 绝对路径 open 等危险调用；
  这是“命令白名单”思路的静态兜底，不是操作系统级沙箱。可在设置中关闭
  `workspace_python_scan`，默认开启。
- 子进程环境白名单：只传 PATH / SystemRoot / TEMP / USERPROFILE 等必要变量，
  不把父进程里的 API Key、代理密码等机密带给模型生成的脚本。
- MCP 写操作/命令执行工具仍由既有 UI 确认门与风险等级控制（未放宽）。
"""

from __future__ import annotations

import re
from typing import Dict, Iterable, List

# (正则, 可读原因)
PYTHON_RULES = (
    (r"\bimport\s+subprocess\b|\bfrom\s+subprocess\b", "禁止子进程 / 命令执行（subprocess）"),
    (
        r"\bos\.system\b|\bos\.popen\b|\bos\.exec[lv]\b|\bos\.spawn",
        "禁止 os.system / os.popen / os.exec 等命令执行",
    ),
    (
        r"\bsocket\b|\burllib\b|\brequests\b|\bhttpx\b|\bhttp\.client\b|\baiohttp\b|\bftplib\b|\bsmtplib\b",
        "禁止网络访问（socket / urllib / requests 等）",
    ),
    (r"\bctypes\b|\bcffi\b", "禁止 ctypes / cffi 调用本地库"),
    (
        r"\beval\s*\(|\bexec\s*\(|\bcompile\s*\(|\b__import__\s*\(|\bimportlib\b",
        "禁止 eval / exec / compile / 动态导入",
    ),
    (r"\bpickle\b|\bmarshal\b|\bshelve\b|\bjoblib\b", "禁止不安全的反序列化模块"),
    (r"\bshutil\.rmtree\b|\bos\.remove\b|\bos\.unlink\b|\bos\.rmdir\b", "禁止删除文件 / 目录"),
    (r"\bwinreg\b|\b_winapi\b|\bmsvcrt\b", "禁止操作注册表 / Win32 底层 API"),
    (
        r"open\s*\([^)]*[\"'][^\"']*(?:\.\./|[A-Za-z]:\\\\|/etc/|/proc/)",
        "禁止用绝对路径或上级目录 open 文件",
    ),
)
_COMPILED = tuple((re.compile(pattern), reason) for pattern, reason in PYTHON_RULES)

# 允许传给工作区脚本的环境变量（大小写不敏感比较）
_SAFE_ENV_KEYS = {
    "PATH", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "TEMP", "TMP",
    "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "COMSPEC", "PATHEXT",
    "LANG", "LC_ALL", "PYTHONIOENCODING", "PYTHONUTF8",
}
# 永远不能传给脚本的敏感变量前缀/关键字
_SECRET_KEY_HINTS = ("KEY", "TOKEN", "SECRET", "PASSWORD", "PASSWD", "CREDENTIAL", "COOKIE", "AUTH")
ALLOWED_INTERPRETERS = {"python", "python3", "py", "python.exe", "python3.exe", "py.exe"}


def scan_python_source(source: str, *, max_chars: int = 500_000) -> List[str]:
    """静态扫描 Python 源码；返回可读的违规原因列表（空列表=通过）。"""
    text = str(source or "")[: int(max_chars)]
    violations: List[str] = []
    for pattern, reason in _COMPILED:
        if pattern.search(text) and reason not in violations:
            violations.append(reason)
    return violations


def safe_subprocess_env(base_env: Iterable | Dict[str, str]) -> Dict[str, str]:
    """只保留白名单环境变量，并剔除任何 Key/Token/Secret 之类的敏感项。"""
    out: Dict[str, str] = {}
    items = base_env.items() if hasattr(base_env, "items") else []
    for key, value in items:
        upper = str(key).upper()
        if upper not in _SAFE_ENV_KEYS:
            continue
        if any(hint in upper for hint in _SECRET_KEY_HINTS):
            continue
        out[str(key)] = str(value)
    out["PYTHONIOENCODING"] = "utf-8"
    return out


def interpreter_allowed(executable: str) -> bool:
    """只允许白名单里的 Python 解释器名（防止把任意 exe 当 Python 跑）。"""
    from pathlib import Path

    name = Path(str(executable or "").strip()).name.lower()
    return name in ALLOWED_INTERPRETERS
