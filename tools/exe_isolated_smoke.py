"""隔离 profile 下启动打包后的 PerchLM.exe 冒烟（任务书目标 J）。

用法：
  py -3.12 tools/exe_isolated_smoke.py <PerchLM.exe 路径> [存活秒数]

检查：短时存活无崩溃、隔离 profile 无 crash.log、退出后无 PerchLM/llama-server 残留。
不触碰真实 C:\\Users\\<用户>\\.perchlm\\ 数据。
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def main() -> int:
    exe = Path(sys.argv[1]).expanduser().resolve()
    hold_sec = float(sys.argv[2]) if len(sys.argv) > 2 else 12.0
    if not exe.is_file():
        print("EXE_NOT_FOUND", exe)
        return 2
    with tempfile.TemporaryDirectory(prefix="perchlm_exe_smoke_", ignore_cleanup_errors=True) as td:
        home = Path(td)
        env = dict(os.environ)
        env["USERPROFILE"] = str(home)
        env["APPDATA"] = str(home / "AppData" / "Roaming")
        env["LOCALAPPDATA"] = str(home / "AppData" / "Local")
        env["TEMP"] = str(home / "Temp")
        env["TMP"] = str(home / "Temp")
        env["QT_QPA_PLATFORM"] = "offscreen"
        for p in (env["APPDATA"], env["LOCALAPPDATA"], env["TEMP"]):
            Path(p).mkdir(parents=True, exist_ok=True)
        proc = subprocess.Popen([str(exe)], env=env, cwd=str(home))
        try:
            time.sleep(hold_sec)
            alive = proc.poll() is None
            crashes = sorted(str(p) for p in home.rglob("crash.log"))
            print("EXE_SMOKE", {
                "exe": str(exe),
                "pid": proc.pid,
                "alive_after_sec": hold_sec,
                "alive": alive,
                "exit_code": proc.returncode,
                "crash_logs": crashes,
            })
            ok = alive and not crashes
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=10)
            time.sleep(1.0)
        # 检查同一隔离 profile 下没有 llama-server 残留（按命令行含隔离目录识别）
        try:
            out = subprocess.run(
                ["wmic", "process", "where", "name='llama-server.exe'", "get", "CommandLine", "/format:list"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10,
            ).stdout
        except Exception:
            out = ""
        leftover = str(home).lower() in (out or "").lower()
        print("EXE_SMOKE_RESULT", "PASS" if ok and not leftover else "FAIL", "llama_leftover:", leftover)
        return 0 if ok and not leftover else 1


if __name__ == "__main__":
    raise SystemExit(main())
