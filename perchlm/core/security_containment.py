"""安全执行与本地服务边界（任务书目标 D）。

层次：
1. import 白名单（AST 静态检查，不是黑名单查调用）；白名单外脚本默认阻止自动执行，
   需要用户确认（diff + 哈希 + 风险提示）。
2. Windows Job Object：KILL_ON_JOB_CLOSE + active process limit=1 + CPU/内存/墙钟上限，
   保证超时/异常时可靠清理且不产生子进程残留。明确不是文件系统沙箱。
3. 本地 API / MCP：Host / Origin 校验 + 强制鉴权，防 DNS rebinding / CSRF。
4. llama-server 短生命周期随机 token：每次启动生成，不把持久 key 放进命令行；
   持久配置密钥可用 Windows DPAPI 加密。
5. MCP 固定命令+参数哈希、环境变量白名单、输出大小与超时上限；进程内插件标注完全信任。
"""

from __future__ import annotations

import ast
import ctypes
import hashlib
import hmac
import json
import os
import secrets
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from perchlm.core.security_policy import safe_subprocess_env

DEFAULT_IMPORT_WHITELIST = frozenset({
    "json", "csv", "math", "pathlib", "re", "datetime", "collections",
    "itertools", "functools", "statistics", "decimal", "fractions",
    "string", "textwrap", "unicodedata", "typing", "dataclasses",
    "enum", "copy", "heapq", "bisect", "array", "random", "hashlib",
    "base64", "binascii", "urllib.parse", "html", "xml.etree.ElementTree",
    "os.path", "sys", "builtins",
})
FORBIDDEN_BUILTINS = frozenset({
    # open 不列入禁用内置：白名单内的 json/csv 数据分析脚本必须能读取输入并
    # 写报告（Path.read_text 等本身也会走 open）。安全边界是暂存区 + 相对路径
    # 静态扫描 + AST/import 白名单 + Job Object，不是一个不完整的 open 黑名单。
    "eval", "exec", "compile", "__import__", "input", "breakpoint", "globals", "locals",
})
FORBIDDEN_BUILTIN_METHODS = frozenset({"getattr", "setattr", "delattr"})


@dataclass
class ImportCheck:
    allowed: bool
    imports: List[str] = field(default_factory=list)
    violations: List[str] = field(default_factory=list)
    requires_confirmation: bool = False
    sha256: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "allowed": self.allowed,
            "imports": self.imports,
            "violations": self.violations,
            "requires_confirmation": self.requires_confirmation,
            "sha256": self.sha256,
        }


def check_import_whitelist(
    source: str,
    *,
    whitelist: Iterable[str] = DEFAULT_IMPORT_WHITELIST,
    allow_outside_with_confirmation: bool = True,
) -> ImportCheck:
    """AST 检查 import 与危险内置调用，返回确定性的放行/确认结论。"""
    text = str(source or "")
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    allowed_set = set(whitelist)
    imports: List[str] = []
    violations: List[str] = []
    try:
        tree = ast.parse(text)
    except SyntaxError as exc:
        return ImportCheck(False, [], [f"syntax_error:{exc.msg}"], False, digest)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                name = alias.name
                imports.append(name)
                if name not in allowed_set and name.split(".")[0] not in allowed_set:
                    violations.append(f"import_not_whitelisted:{name}")
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            imports.append(module)
            if module not in allowed_set and module.split(".")[0] not in allowed_set:
                violations.append(f"import_not_whitelisted:{module}")
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in FORBIDDEN_BUILTINS:
                violations.append(f"forbidden_builtin:{node.func.id}")
            elif node.func.id in FORBIDDEN_BUILTIN_METHODS:
                violations.append(f"dynamic_attribute_access:{node.func.id}")
    # 允许 pathlib.Path 写文件在正常业务中使用，但禁止绝对路径穿越暂存区由 Staging 边界负责。
    requires_confirmation = bool(violations) and allow_outside_with_confirmation
    return ImportCheck(
        allowed=not violations,
        imports=sorted(set(imports)),
        violations=violations,
        requires_confirmation=requires_confirmation,
        sha256=digest,
    )


class _BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_uint32),
        ("SchedulingClass", ctypes.c_uint32),
    ]


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BASIC_LIMIT_INFORMATION),
        ("IoInfo", _IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class JobObjectGuard:
    """Windows Job Object 进程容器；非 Windows 平台降级为普通进程 + 超时。"""

    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
    JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
    JOB_OBJECT_LIMIT_PROCESS_TIME = 0x00000100
    JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200

    def __init__(self, timeout_sec: float = 60.0, memory_mb: int = 1024):
        self.timeout_sec = float(timeout_sec)
        self.memory_mb = int(memory_mb)
        self.supported = sys.platform == "win32"

    def run(
        self,
        command: Sequence[str],
        *,
        cwd: Optional[str] = None,
        env: Optional[Dict[str, str]] = None,
    ) -> subprocess.CompletedProcess:
        clean_env = safe_subprocess_env(env if env is not None else os.environ)
        if not self.supported:
            return subprocess.run(
                list(command), cwd=cwd, env=clean_env, capture_output=True,
                text=True, encoding="utf-8", errors="replace", timeout=self.timeout_sec,
            )
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        kernel32.CreateJobObjectW.restype = ctypes.c_void_p
        kernel32.SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32]
        kernel32.SetInformationJobObject.restype = ctypes.c_int
        kernel32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        kernel32.AssignProcessToJobObject.restype = ctypes.c_int
        kernel32.TerminateJobObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            raise OSError("CreateJobObjectW failed")
        try:
            info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            flags = (
                self.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                | self.JOB_OBJECT_LIMIT_ACTIVE_PROCESS
                | self.JOB_OBJECT_LIMIT_PROCESS_TIME
                | self.JOB_OBJECT_LIMIT_JOB_MEMORY
            )
            basic = info.BasicLimitInformation
            basic.LimitFlags = flags
            basic.ActiveProcessLimit = 1
            basic.PerProcessUserTimeLimit = int(self.timeout_sec * 10_000_000)
            basic.PerJobUserTimeLimit = int(self.timeout_sec * 10_000_000)
            info.JobMemoryLimit = self.memory_mb * 1024 * 1024
            info.ProcessMemoryLimit = self.memory_mb * 1024 * 1024
            ok = kernel32.SetInformationJobObject(
                job, 9, ctypes.byref(info), ctypes.sizeof(info)
            )  # JobObjectExtendedLimitInformation = 9
            if not ok:
                raise OSError("SetInformationJobObject failed")
            proc = subprocess.Popen(
                list(command), cwd=cwd, env=clean_env,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            try:
                proc_handle = getattr(proc, "_handle", None)
                if proc_handle is None or not kernel32.AssignProcessToJobObject(job, proc_handle):
                    proc.kill()
                    raise OSError("AssignProcessToJobObject failed")
                stdout, stderr = proc.communicate(timeout=self.timeout_sec)
                return subprocess.CompletedProcess(
                    list(command), proc.returncode, stdout or "", stderr or ""
                )
            except subprocess.TimeoutExpired:
                kernel32.TerminateJobObject(job, 1)
                proc.kill()
                proc.communicate(timeout=5)
                raise
        finally:
            kernel32.CloseHandle(job)


def validate_local_request(
    *,
    host: str,
    origin: str = "",
    authorization: str = "",
    expected_api_key: str,
    allowed_hosts: Iterable[str] = ("127.0.0.1", "localhost", "[::1]"),
    allowed_origins: Optional[Iterable[str]] = None,
) -> Tuple[bool, str]:
    """校验本地 API/MCP 请求：Host 白名单 + Origin 校验 + 强制 Bearer api_key。"""
    from urllib.parse import urlparse

    raw_host = str(host or "").strip().lower().split(":")[0].strip("[]")
    if raw_host not in {h.strip("[]").lower() for h in allowed_hosts}:
        return False, "invalid_host"
    provided = str(authorization or "").strip()
    if not provided.lower().startswith("bearer "):
        return False, "missing_api_key"
    token = provided[7:].strip()
    if not expected_api_key or not hmac.compare_digest(token, str(expected_api_key)):
        return False, "invalid_api_key"
    origin = str(origin or "").strip()
    if origin:
        parsed = urlparse(origin)
        origin_host = (parsed.hostname or "").lower()
        if origin_host not in {h.strip("[]").lower() for h in allowed_hosts}:
            return False, "invalid_origin"
        if allowed_origins is not None and origin not in set(allowed_origins):
            return False, "origin_not_allowed"
    return True, "ok"


class ShortLivedToken:
    """每次启动随机生成的短生命周期 token，避免持久 key 暴露在 llama-server 命令行。"""

    def __init__(self, ttl_sec: float = 3600.0, prefix: str = "pls_"):
        self.value = f"{prefix}{secrets.token_urlsafe(24)}"
        self.created_at = time.monotonic()
        self.ttl_sec = float(ttl_sec)

    def valid(self, token: str, *, now: Optional[float] = None) -> bool:
        current = time.monotonic() if now is None else now
        return (
            current - self.created_at <= self.ttl_sec
            and hmac.compare_digest(str(token or ""), self.value)
        )

    def rotate(self) -> "ShortLivedToken":
        return ShortLivedToken(ttl_sec=self.ttl_sec)


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.c_void_p)]


def _dpapi_crypt32():
    import ctypes.wintypes as wintypes
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB), wintypes.LPCWSTR, ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_DATA_BLOB),
    ]
    crypt32.CryptProtectData.restype = wintypes.BOOL
    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB), ctypes.POINTER(wintypes.LPWSTR), ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_DATA_BLOB),
    ]
    crypt32.CryptUnprotectData.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    return crypt32, kernel32


def dpapi_protect(data: str, *, entropy: bytes = b"PerchLM.LocalConfig.v1") -> str:
    """Windows DPAPI 加密本地持久化密钥；返回 base64。非 Windows 返回原文并标注。"""
    import base64

    raw = str(data).encode("utf-8")
    if sys.platform != "win32":
        return base64.b64encode(raw).decode("ascii") + ":PLAINTEXT_FALLBACK"
    crypt32, kernel32 = _dpapi_crypt32()
    buf_in = ctypes.create_string_buffer(raw, len(raw))
    ent_buf = ctypes.create_string_buffer(entropy, len(entropy))
    blob_in = _DATA_BLOB(len(raw), ctypes.cast(buf_in, ctypes.c_void_p))
    ent = _DATA_BLOB(len(entropy), ctypes.cast(ent_buf, ctypes.c_void_p))
    blob_out = _DATA_BLOB(0, None)
    if not crypt32.CryptProtectData(ctypes.byref(blob_in), None, ctypes.byref(ent), None, None, 0, ctypes.byref(blob_out)):
        raise OSError("CryptProtectData failed")
    try:
        encrypted = ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)
    return base64.b64encode(encrypted).decode("ascii")


def dpapi_unprotect(payload: str, *, entropy: bytes = b"PerchLM.LocalConfig.v1") -> str:
    import base64

    text = str(payload or "")
    if text.endswith(":PLAINTEXT_FALLBACK"):
        return base64.b64decode(text[: -len(":PLAINTEXT_FALLBACK")]).decode("utf-8")
    if sys.platform != "win32":
        raise OSError("DPAPI unavailable on this platform")
    crypt32, kernel32 = _dpapi_crypt32()
    raw = base64.b64decode(text)
    buf_in = ctypes.create_string_buffer(raw, len(raw))
    ent_buf = ctypes.create_string_buffer(entropy, len(entropy))
    blob_in = _DATA_BLOB(len(raw), ctypes.cast(buf_in, ctypes.c_void_p))
    ent = _DATA_BLOB(len(entropy), ctypes.cast(ent_buf, ctypes.c_void_p))
    blob_out = _DATA_BLOB(0, None)
    if not crypt32.CryptUnprotectData(ctypes.byref(blob_in), None, ctypes.byref(ent), None, None, 0, ctypes.byref(blob_out)):
        raise OSError("CryptUnprotectData failed")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData).decode("utf-8")
    finally:
        kernel32.LocalFree(blob_out.pbData)


@dataclass
class McpTrustRecord:
    name: str
    command_hash: str
    env_allowlist: List[str] = field(default_factory=list)
    max_output_bytes: int = 1_000_000
    timeout_sec: float = 30.0
    trust_level: str = "external_process"
    confirmed: bool = False

    @staticmethod
    def hash_command(command: Sequence[str]) -> str:
        return hashlib.sha256(json.dumps(list(command), ensure_ascii=False).encode("utf-8")).hexdigest()

    @property
    def changed(self) -> bool:
        return False  # 由调用方与已确认记录比较 command_hash


IN_PROCESS_PLUGIN_TRUST = "full_trust_no_sandbox"
