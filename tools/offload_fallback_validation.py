"""验证 -ngl 全量推荐与 OOM 自动降层（真实 llama-server，离屏 UI）。

用法：py -3.12 tools/offload_fallback_validation.py --out-dir eval_reports/v411_ngl
流程：1) 先用一个真实 llama-server 占住显存；2) 用真实 LibraryPage 启动同一 7B，
      观察是否按阶梯自动降层并在界面给人话提示；3) 输出状态变化日志与截图。
不修改模型文件、不改变加载策略。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", default=str(ROOT / "eval_reports" / "v411_ngl"))
    ap.add_argument("--model", default=r"C:\Users\<用户>\.perchlm\models\Qwen\Qwen2.5-7B-Instruct\Q4_K_M\Qwen2.5-7B-Instruct-Q4_K_M.gguf")
    ap.add_argument("--occupier-ngl", type=int, default=28)
    ap.add_argument("--no-occupy", action="store_true")
    ap.add_argument(
        "--force-context", type=int, default=0,
        help="用超大上下文制造真实 OOM（如 98304），验证自动降层；0 表示用自动上下文。",
    )
    args = ap.parse_args()
    out = Path(args.out_dir); out.mkdir(parents=True, exist_ok=True)
    log = ["# -ngl 全量与 OOM 降层验证"]
    model = Path(args.model)
    exe = ROOT / "vendor" / "llama-server.exe"

    occupier = None
    occupy_log = out / "occupier.log"
    if not args.no_occupy:
        if occupy_log.exists():
            occupy_log.unlink()
        occupier = subprocess.Popen(
            [str(exe), "-m", str(model), "--host", "127.0.0.1", "--port", "11570", "-c", "4096",
             "-ngl", str(args.occupier_ngl), "-t", "4", "--api-key", "occupy_key",
             "--log-file", str(occupy_log), "-lv", "5"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        ready = False
        for _ in range(120):
            time.sleep(1)
            if occupier.poll() is not None:
                break
            try:
                import urllib.request
                req = urllib.request.Request("http://127.0.0.1:11570/health", headers={"Authorization": "Bearer occupy_key"})
                if urllib.request.urlopen(req, timeout=2).status == 200:
                    ready = True; break
            except Exception:
                continue
        log.append(f"占用显存进程 ready={ready} pid={occupier.pid}")

    try:
        from PySide6.QtGui import QFont, QFontDatabase
        from PySide6.QtWidgets import QApplication
        from perchlm.core.config import AppConfig
        from perchlm.core.hardware import HardwareDetector, HardwareRecommendationEngine, compute_offload_plan
        from perchlm.core.inference import InferenceScheduler
        from perchlm.core.repository import LocalModelRecord
        from perchlm.ui.pages.library_page import LibraryPage

        profile = HardwareDetector().collect()
        engine = HardwareRecommendationEngine()
        card = engine.recommend(profile)
        plan = compute_offload_plan(profile, model_path=str(model), param_billions=7.0, context_tokens=4096)
        gpu = profile.get_primary_gpu()
        log += [
            f"总显存={gpu.total_vram_gb}GB 空闲显存={gpu.free_vram_gb}GB（被占用中，仅提示用）",
            f"自动计划：-ngl {plan['ngl']}/{plan['total_layers']} mode={plan['mode']} 阶梯={plan['ladder']}",
            f"计划理由：{plan['reason']}",
        ]
        app = QApplication.instance() or QApplication([])
        for font_file in (r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\seguiemj.ttf"):
            if Path(font_file).is_file():
                QFontDatabase.addApplicationFont(font_file)
        app.setFont(QFont("Microsoft YaHei UI", 10))
        cfg = AppConfig()
        cfg.default_port = 11571
        scheduler = InferenceScheduler()
        page = LibraryPage(
            config=cfg, scheduler=scheduler,
            get_card=lambda: card,
            on_api_status_changed=lambda *_: None,
            on_active_model_changed=lambda *_: None,
            is_chat_busy=lambda: False,
            get_profile=lambda: profile,
        )
        page.resize(1180, 800)
        try:
            from perchlm.ui.styles import build_dark_qss

            page.setStyleSheet(build_dark_qss(cfg.font_size))
        except Exception:
            pass
        try:
            page.config.download_dir = r"C:\Users\<用户>\.perchlm\models"
            page.scan_and_refresh()
        except Exception:
            pass
        page.show()
        rec = LocalModelRecord(
            model_id="probe-7b", name=model.stem, file_path=str(model),
            size_bytes=model.stat().st_size, mtime=model.stat().st_mtime,
            param_size="7B", quant_type="Q4_K_M", model_format="GGUF",
        )
        seen = []
        if args.force_context > 0:
            # 真实 OOM 场景：上下文超大到显存放不下，验证阶梯降层（模型文件与后端不变）。
            from perchlm.core.inference import BackendType, ModelFormat, InferenceLaunchConfig

            big_plan = compute_offload_plan(
                profile, model_path=str(model), param_billions=7.0, context_tokens=args.force_context,
            )
            big_plan["ladder"] = [big_plan["total_layers"], int(big_plan["total_layers"] * 0.75), int(big_plan["total_layers"] * 0.5), 0]
            cfg = InferenceLaunchConfig(
                backend=BackendType.LLAMA_CPP, backend_executable=exe, model_path=model,
                model_format=ModelFormat.GGUF, host="127.0.0.1", port=cfg.default_port,
                api_key=cfg.api_key, context_size=args.force_context,
                gpu_layers=big_plan["total_layers"], offload_backend="GPU", offload_plan=big_plan,
                log_file=out / "fallback_llama.log",
            )
            log.append(f"强制上下文={args.force_context}，初始 -ngl={cfg.gpu_layers}/{big_plan['total_layers']}（制造真实 OOM）")
            errs = scheduler.start(cfg)
            if errs:
                log.append(f"启动即失败：{errs}")
            else:
                page._begin_offload_watch(cfg, rec)
        else:
            page._launch_record(rec, show_error=False)
        deadline = time.monotonic() + 260
        last = None
        while time.monotonic() < deadline:
            app.processEvents()
            text = page.api_status_lbl.text()
            if text and text != last:
                seen.append(text); last = text
                if "已自动把显卡层数" in text:
                    app.processEvents()
                    saved = page.grab().save(str(out / "oom_downgrade_notice.png"))
                    log.append(f"降层提示截图 saved={saved}")
            if not page._offload_timer.isActive() and seen:
                break
            time.sleep(0.2)
        app.processEvents()
        shot = out / "oom_fallback_ui.png"
        page.grab().save(str(shot))
        log.append("界面状态变化：")
        log += [f"  - {s}" for s in seen]
        active = scheduler.active_config
        if active is not None:
            log.append(f"最终生效 -ngl={active.gpu_layers} 后端={active.offload_backend}")
        errors = scheduler.start.__self__ if False else None
        scheduler.stop()
        page.close()
        log.append(f"screenshot={shot.name}")
    finally:
        if occupier is not None and occupier.poll() is None:
            occupier.terminate()
            try:
                occupier.wait(timeout=5)
            except Exception:
                occupier.kill()
    (out / "ngl_validation.log").write_text("\n".join(log), encoding="utf-8")
    print("\n".join(log))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
