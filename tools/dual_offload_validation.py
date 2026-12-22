"""双模型（7B + 1.5B）合并预算实测：主模型全量、子模型走 CPU，记录层数与显存占用。

用法：py -3.12 tools/dual_offload_validation.py --out-dir eval_reports/v412_dual
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

MAIN = r"C:\Users\<用户>\.perchlm\models\Qwen\Qwen2.5-7B-Instruct\Q4_K_M\Qwen2.5-7B-Instruct-Q4_K_M.gguf"
SUB = r"C:\Users\<用户>\.perchlm\models\Qwen\Qwen2.5-1.5B-Instruct\Q4_K_M\qwen2.5-1.5b-instruct-q4_k_m.gguf"


def _health(url: str, key: str, timeout: float = 2.0) -> bool:
    try:
        req = urllib.request.Request(url.rstrip("/") + "/models", headers={"Authorization": f"Bearer {key}"})
        return int(getattr(urllib.request.urlopen(req, timeout=timeout), "status", 200)) == 200
    except Exception:
        return False


def _chat(base: str, key: str, prompt: str, max_tokens: int = 16) -> dict:
    body = json.dumps({"model": "local", "messages": [{"role": "user", "content": prompt}],
                       "max_tokens": max_tokens, "temperature": 0}).encode("utf-8")
    req = urllib.request.Request(base.rstrip("/") + "/chat/completions", data=body,
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=300) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _memory_from_log(log_path: Path) -> str:
    try:
        text = log_path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return ""
    lines = [ln for ln in text.splitlines() if "memory breakdown [" in ln or "load_tensors: offloaded" in ln
             or "model buffer size =" in ln or "KV buffer size =" in ln or "compute buffer size =" in ln
             or "|   - Vulkan0" in ln or "|   - Host" in ln]
    return "\n".join(lines[:14])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", default=str(ROOT / "eval_reports" / "v412_dual"))
    ap.add_argument("--main", default=MAIN)
    ap.add_argument("--sub", default=SUB)
    ap.add_argument("--port", type=int, default=11590)
    args = ap.parse_args()
    out = Path(args.out_dir); out.mkdir(parents=True, exist_ok=True)
    from perchlm.core.config import AppConfig
    from perchlm.core.hardware import (
        HardwareDetector, compute_offload_plan, dual_offload_plan, model_layer_count, model_spec_from_path,
    )
    from perchlm.core.local_team import LocalSubagentServer

    profile = HardwareDetector().collect()
    main_path, sub_path = Path(args.main), Path(args.sub)
    main_size, main_param = model_spec_from_path(str(main_path))
    sub_size, sub_param = model_spec_from_path(str(sub_path))
    plan = dual_offload_plan(
        profile,
        {"model_path": str(main_path), "weight_gb": main_size, "param_billions": main_param, "context_tokens": 4096},
        {"model_path": str(sub_path), "weight_gb": sub_size, "param_billions": sub_param, "context_tokens": 2048},
    )
    log = [
        "# 双模型 7B + 1.5B 合并预算实测",
        f"总显存={profile.get_primary_gpu().total_vram_gb}GB 总内存={profile.total_ram_gb}GB",
        f"策略：{plan['strategy']}",
        f"主模型(7B)：-ngl={plan['main']['ngl']}/{plan['main']['total_layers']} mode={plan['main']['mode']} "
        f"估算={plan['main']['fit']['estimated_gb']}GB",
        f"子模型(1.5B)：-ngl={plan['sub']['ngl']}/{plan['sub']['total_layers']} mode={plan['sub']['mode']}",
        f"显存安全线={plan['safe_line_gb']}GB 剩余={plan['leftover_gb']}GB",
    ]
    cfg = AppConfig()
    main_log = out / "main_7b.log"
    sub_log = out / "sub_1_5b.log"
    for p in (main_log, sub_log):
        if p.exists():
            p.unlink()
    proc = subprocess.Popen(
        [str(ROOT / "vendor" / "llama-server.exe"), "-m", str(main_path), "--host", "127.0.0.1",
         "--port", str(args.port), "-c", "4096", "-ngl", str(plan["main"]["ngl"]), "-t", "8",
         "--api-key", "dual_key", "--log-file", str(main_log), "-lv", "5"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    main_url = f"http://127.0.0.1:{args.port}/v1"
    sub_server = None
    try:
        ready = False
        for _ in range(120):
            time.sleep(1)
            if proc.poll() is not None:
                break
            if _health(main_url, "dual_key"):
                ready = True; break
        log.append(f"主模型就绪={ready}")
        if ready:
            resp = _chat(main_url, "dual_key", "只回复 OK")
            log.append(f"主模型生成：{resp.get('usage', {})} tps={round(float((resp.get('timings') or {}).get('predicted_per_second') or 0), 2)}")
        sub_server = LocalSubagentServer(cfg, str(sub_path), context_size=2048, threads=4)
        ok, msg = sub_server.start(timeout=120)
        log.append(f"子模型(CPU)就绪={ok} {msg}")
        if ok and sub_server.endpoint_url:
            sub_base = sub_server.endpoint_url.rstrip("/")
            if not sub_base.endswith("/v1"):
                sub_base += "/v1"
            if _health(sub_base, sub_server.api_key):
                resp = _chat(sub_base, sub_server.api_key, "只回复 OK")
                log.append(f"子模型生成：{resp.get('usage', {})}")
        log += ["## 主模型日志（层数与显存）", _memory_from_log(main_log)]
        # 子模型日志路径由 LocalSubagentServer 内部生成，尽量从 scheduler 日志里读命令
        try:
            cmds = [entry.message for entry in sub_server.scheduler.logs if "启动推理后端" in entry.message]
            if cmds:
                log.append("## 子模型启动命令\n" + cmds[-1])
        except Exception:
            pass
        log.append(f"## 合并结果：7B -ngl {plan['main']['ngl']}（显存） + 1.5B -ngl {plan['sub']['ngl']}（CPU）")
    finally:
        try:
            if sub_server is not None:
                sub_server.stop()
        except Exception:
            pass
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except Exception:
                proc.kill()
    (out / "dual_validation.log").write_text("\n".join(log), encoding="utf-8")
    print("\n".join(log))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
