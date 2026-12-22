"""模块 4：多平台硬件探测（NVIDIA CUDA / Apple Metal / CPU 回退）、进程管理与沙箱提示。"""

from __future__ import annotations

import os
import platform
import shutil
import signal
import subprocess
import sys
from dataclasses import dataclass
from typing import Any, Dict, List, Optional


def _hidden_process_kwargs() -> Dict[str, Any]:
    if sys.platform == "win32":
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = subprocess.SW_HIDE
        return {"creationflags": subprocess.CREATE_NO_WINDOW, "startupinfo": startupinfo}
    return {}


@dataclass
class AcceleratorRecommendation:
    os_type: str
    accelerator: str   # "cuda" | "metal" | "rocm" | "cpu"
    device_name: str
    vram_gb: float
    backend: str
    gpu_layers: int
    note: str


def detect_cross_platform_accelerator(
    *,
    system_override: Optional[str] = None,
    machine_override: Optional[str] = None,
    nvidia_vram_gb: Optional[float] = None,
) -> AcceleratorRecommendation:
    """跨平台 GPU 探测：优先 NVIDIA CUDA / Apple Silicon Metal，无 GPU 自动回退 CPU。"""
    sys_name = (system_override or platform.system()).lower()
    arch = (machine_override or platform.machine()).lower()

    # 1. macOS Apple Silicon -> Metal
    if sys_name == "darwin" and ("arm" in arch or "aarch64" in arch):
        return AcceleratorRecommendation(
            os_type="macos",
            accelerator="metal",
            device_name="Apple Silicon Unified GPU (Metal)",
            vram_gb=0.0,
            backend="llama.cpp Metal",
            gpu_layers=-1,
            note="Apple Silicon 原生支持 Metal 统一内存加速（待验证：需在 macOS 实机测试 Metal 吞吐）。",
        )

    # 2. Windows / Linux -> NVIDIA CUDA
    if nvidia_vram_gb is None and shutil.which("nvidia-smi"):
        try:
            out = subprocess.check_output(
                ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
                text=True,
                timeout=3,
                **_hidden_process_kwargs(),
            ).strip().splitlines()[0]
            name, mem_mb = [x.strip() for x in out.split(",")]
            return AcceleratorRecommendation(
                os_type="windows" if sys_name.startswith("win") else "linux",
                accelerator="cuda",
                device_name=name,
                vram_gb=round(float(mem_mb) / 1024.0, 2),
                backend="llama.cpp CUDA",
                gpu_layers=-1,
                note="检测到 NVIDIA GPU，默认启用 CUDA 加速。",
            )
        except Exception:
            pass
    elif nvidia_vram_gb is not None and nvidia_vram_gb > 0:
        return AcceleratorRecommendation(
            os_type="windows" if sys_name.startswith("win") else "linux",
            accelerator="cuda",
            device_name="NVIDIA CUDA GPU",
            vram_gb=nvidia_vram_gb,
            backend="llama.cpp CUDA",
            gpu_layers=-1,
            note="检测到 NVIDIA GPU，启用 CUDA 加速。",
        )

    # 3. 无 GPU 自动回退 CPU
    return AcceleratorRecommendation(
        os_type=sys_name,
        accelerator="cpu",
        device_name=platform.processor() or "Generic CPU",
        vram_gb=0.0,
        backend="llama.cpp CPU",
        gpu_layers=0,
        note="未检测到受支持的独立 GPU，已自动回退至 CPU 推理模式。",
    )


class ManagedProcessGroup:
    """跨平台子进程管理器（llama.cpp / MCP Server / 独立更新器），确保退出时无僵尸进程。"""

    def __init__(self) -> None:
        self._procs: Dict[str, subprocess.Popen] = {}

    def spawn(self, name: str, cmd: List[str], env: Optional[Dict[str, str]] = None) -> subprocess.Popen:
        self.terminate(name)
        kwargs: Dict[str, object] = {
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "env": {**os.environ, **(env or {})},
        }
        if platform.system() == "Windows":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(
                subprocess, "CREATE_NO_WINDOW", 0
            )
            kwargs.update(_hidden_process_kwargs())
        else:
            kwargs["start_new_session"] = True
        proc = subprocess.Popen(cmd, **kwargs)  # type: ignore[arg-type]
        self._procs[name] = proc
        return proc

    def terminate(self, name: str, timeout: float = 4.0) -> None:
        proc = self._procs.pop(name, None)
        if not proc or proc.poll() is not None:
            return
        try:
            if platform.system() != "Windows":
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            else:
                proc.terminate()
            proc.wait(timeout=timeout)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=2.0)
            except Exception:
                pass

    def terminate_all(self) -> None:
        for name in list(self._procs.keys()):
            self.terminate(name)


def get_sandbox_advisory(system_override: Optional[str] = None) -> Dict[str, str]:
    """平台权限与沙箱差异提示。"""
    sys_name = (system_override or platform.system()).lower()
    if sys_name.startswith("win"):
        return {
            "platform": "windows",
            "sandbox_mode": "user_token",
            "notice": "Windows 未签名二进制可能触发 SmartScreen 提示；写操作工具与插件需用户显式授权。",
        }
    if sys_name == "darwin":
        return {
            "platform": "macos",
            "sandbox_mode": "hardened_runtime",
            "notice": "macOS 需通过 Developer ID 签名与 notarytool 公证，首次访问本地目录会弹出 TCC 授权框（待验证）。",
        }
    return {
        "platform": "linux",
        "sandbox_mode": "unconfined_notice",
        "notice": "Linux 默认无强制应用沙箱，建议使用最小权限普通用户运行并审慎授权写/命令类 MCP 工具。",
    }
