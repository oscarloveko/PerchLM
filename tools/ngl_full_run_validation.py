"""本机真机验收：走应用真实推荐函数取 -ngl，全量加载 7B 并生成 128 tokens 测速。

用法：py -3.12 tools/ngl_full_run_validation.py --out-dir eval_reports/v412_full
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

MODEL = r"C:\Users\<用户>\.perchlm\models\Qwen\Qwen2.5-7B-Instruct\Q4_K_M\Qwen2.5-7B-Instruct-Q4_K_M.gguf"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", default=str(ROOT / "eval_reports" / "v412_full"))
    ap.add_argument("--model", default=MODEL)
    ap.add_argument("--port", type=int, default=11595)
    ap.add_argument("--max-tokens", type=int, default=128)
    args = ap.parse_args()
    out = Path(args.out_dir); out.mkdir(parents=True, exist_ok=True)
    from perchlm.core.config import DEFAULT_APP_HOME, AppConfig
    from perchlm.core.hardware import HardwareDetector, HardwareRecommendationEngine, parse_llama_memory_log
    from perchlm.core.inference import (
        BackendType, InferenceLaunchConfig, InferenceScheduler, ModelFormat,
    )

    cfg_app = AppConfig()
    profile = HardwareDetector().collect()
    card = HardwareRecommendationEngine().recommend(profile)
    log_file = out / "llama_full.log"
    if log_file.exists():
        log_file.unlink()
    cfg = InferenceLaunchConfig(
        backend=BackendType.LLAMA_CPP,
        backend_executable=ROOT / "vendor" / "llama-server.exe",
        model_path=Path(args.model),
        model_format=ModelFormat.GGUF,
        host="127.0.0.1", port=args.port, context_size=4096,
        api_key="perchlm_full_run", log_file=log_file,
    )
    scheduler = InferenceScheduler()
    cfg = scheduler.apply_hardware_recommendation(cfg, card, profile=profile)
    cmd = scheduler.build_command(cfg)
    plan = cfg.offload_plan or {}
    lines = [
        "# 本机真机：应用真实推荐函数取 -ngl，全量加载 7B 并测速",
        f"- GPU: {profile.get_primary_gpu().name} 总显存={profile.get_primary_gpu().total_vram_gb}GB",
        f"- 推荐范围: {card.param_range}；-ngl={cfg.gpu_layers}/{plan.get('total_layers')} mode={plan.get('mode')}",
        f"- 理由: {plan.get('reason')}",
        f"- 上下文: {cfg.context_size}；后端: {cfg.offload_backend}",
        f"- 启动命令: {' '.join(cmd)}",
    ]
    errors = scheduler.start(cfg)
    if errors:
        lines.append(f"启动失败: {errors}")
        (out / "ngl_full_run.log").write_text("\n".join(lines), encoding="utf-8")
        print("\n".join(lines)); return 1
    base = scheduler.get_openai_endpoint_info()
    url = str(base.get("base_url") or "").rstrip("/")
    key = str(base.get("api_key") or "")
    try:
        ready = False
        for _ in range(120):
            time.sleep(1)
            try:
                req = urllib.request.Request(url + "/models", headers={"Authorization": f"Bearer {key}"})
                if urllib.request.urlopen(req, timeout=2).status == 200:
                    ready = True; break
            except Exception:
                continue
        lines.append(f"- 就绪: {ready}")
        prompt = "请详细介绍月球基地的建设方案，涵盖选址、能源、生命保障三个方面，至少写 200 字。"
        for turn in (1, 2):
            body = json.dumps({
                "model": "local",
                "messages": [{"role": "user", "content": prompt}],
                "max_tokens": args.max_tokens, "temperature": 0.7,
            }).encode("utf-8")
            req = urllib.request.Request(url + "/chat/completions", data=body,
                                         headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=600) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            timing = payload.get("timings") or {}
            lines.append(
                f"- 第{turn}次生成: tokens={payload.get('usage', {}).get('completion_tokens')} "
                f"predicted_per_second={round(float(timing.get('predicted_per_second') or 0), 2)} "
                f"prompt_per_second={round(float(timing.get('prompt_per_second') or 0), 2)}"
            )
        parsed = parse_llama_memory_log(log_file)
        lines.append(f"- llama.cpp 日志解析: {parsed}")
        text = log_file.read_text(encoding="utf-8", errors="replace") if log_file.is_file() else ""
        for row in text.splitlines():
            if "offloaded " in row or "memory breakdown [" in row or "|   - Vulkan0" in row or "|   - Host" in row:
                lines.append("  " + row.strip())
    finally:
        scheduler.stop()
    (out / "ngl_full_run.log").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
