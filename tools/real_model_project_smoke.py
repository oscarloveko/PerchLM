from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(os.environ.get("PERCHLM_SMOKE_ROOT") or tempfile.mkdtemp(prefix="perchlm_real_smoke_"))
SRC = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SRC))

from PySide6.QtCore import QCoreApplication
from perchlm.core.config import AppConfig
from perchlm.core.diagnostics import RunRecorder
from perchlm.core.extension_center import ExtensionCenter
from perchlm.core.inference import (
    BackendType,
    InferenceLaunchConfig,
    InferenceScheduler,
    ModelFormat,
)
from perchlm.core.model_capabilities import check_endpoint_health
from perchlm.ui.pages.extensions_page import _AgentWorker

MAIN_MODEL = Path(os.environ.get(
    "PERCHLM_MAIN_MODEL",
    r"C:\Users\<用户>\.perchlm\models\Qwen\Qwen2.5-7B-Instruct\Q4_K_M\Qwen2.5-7B-Instruct-Q4_K_M.gguf",
))
SUB_MODEL = Path(os.environ.get(
    "PERCHLM_SUB_MODEL",
    r"C:\Users\<用户>\.perchlm\models\Qwen\Qwen2.5-1.5B-Instruct\Q4_K_M\qwen2.5-1.5b-instruct-q4_k_m.gguf",
))
WORKSPACE = ROOT / ("real_workspace_" + time.strftime("%Y%m%d_%H%M%S"))
WORKSPACE.mkdir(parents=True, exist_ok=True)
(WORKSPACE / "data.json").write_text('{"champion":"旧数据","age":0,"country":"旧"}', encoding="utf-8")
(WORKSPACE / "summarize.py").write_text("print('旧脚本，不应该被当作本轮运行')\n", encoding="utf-8")

REQUEST = """联网搜索：2026年温网女单冠军是谁、她多大年纪、来自哪个国家。

然后在本地项目里做一个小工具，要求真的写文件、真的运行脚本：
1. 先委派子模型复核冠军、冠军年龄、冠军国籍三项是否一致，并写出依据，不要只靠主模型自己答。
2. 在工作区写 data.json，记录冠军、冠军年龄、冠军国籍和来源。
3. 写 summarize.py：只用标准库读取 data.json，打印冠军、冠军年龄、冠军国籍和来源数量，再把同样内容写入 README.md（包含“运行结果”）。不要删除文件。
4. 运行 summarize.py，确认成功退出且输出含冠军名字。
5. 最终回答里列出你创建的文件路径。

查不到的事实一律写“未查到”，不许用模型记忆编；必须实际委派子模型至少一次，不要只靠主模型自己答。"""

if os.environ.get("PERCHLM_SMOKE_REQUEST_FILE"):
    REQUEST = Path(os.environ["PERCHLM_SMOKE_REQUEST_FILE"]).read_text(encoding="utf-8-sig").strip()

GOAL = REQUEST + (
    "\n\n【协作要求】本轮必须实际调用 delegate_task，至少一次，让子模型参与。"
    "\n【本地项目模式】请真正创建或修改文件，脚本失败先修改再运行，不要删除旧文件；"
    "同名文件覆盖前程序会自动备份。完成后列出文件路径。"
)


def log(*args):
    print(*args, flush=True)


def main() -> int:
    app = QCoreApplication([])
    scheduler = InferenceScheduler()
    key = "perchlm-real-e2e-key"
    port = InferenceScheduler.find_available_port("127.0.0.1", 11435)
    endpoint = f"http://127.0.0.1:{port}/v1"
    results = []
    errors = []
    steps = []
    subagent_events = []
    try:
        cfg = InferenceLaunchConfig(
            backend=BackendType.LLAMA_CPP,
            backend_executable=SRC / "vendor" / "llama-server.exe",
            model_path=MAIN_MODEL,
            model_format=ModelFormat.GGUF,
            host="127.0.0.1",
            port=port,
            context_size=4096,
            gpu_layers=20,
            threads=4,
            api_key=key,
            prompt_char_budget=5200,
            max_output_tokens=1024,
        )
        start_errors = scheduler.start(cfg)
        if start_errors:
            log("MAIN_START_ERROR", start_errors)
            return 2
        deadline = time.monotonic() + 150
        healthy = False
        while time.monotonic() < deadline:
            ok, message = check_endpoint_health(endpoint, api_key=key, timeout=2.0)
            if ok:
                healthy = True
                break
            if not scheduler.is_running():
                log("MAIN_EXITED", message)
                break
            time.sleep(1)
        if not healthy:
            log("MAIN_HEALTH_TIMEOUT")
            return 2
        log("MAIN_READY", endpoint)

        config = AppConfig(
            llama_server_path=str(SRC / "vendor" / "llama-server.exe"),
            default_host="127.0.0.1",
            default_port=port,
            api_key=key,
            search_cache_ttl_minutes=0,
            agent_execution_mode="auto",
        )
        center = ExtensionCenter(ROOT / "real_app_home", restore_plugins=False)
        worker = _AgentWorker(
            center,
            endpoint,
            key,
            GOAL,
            6,
            app_config=config,
            simple_subagent_model=str(SUB_MODEL),
            simple_role="assistant",
            web_search_enabled=True,
            workspace_dir=str(WORKSPACE),
            search_query="2026年温网女单冠军是谁",
            current_request=REQUEST,
            prompt_char_budget=5200,
            max_output_tokens=1024,
            model_path=str(MAIN_MODEL),
        )
        worker.recorder = RunRecorder(ROOT / "real_runs.jsonl")
        original_plain = worker._plain_model_answer

        def _logged_plain(prompt, *args, **kwargs):
            try:
                raw = original_plain(prompt, *args, **kwargs)
                log("PLAIN", kwargs.get("extract", True), repr(raw[:1800]))
                return raw
            except Exception as exc:
                log("PLAIN_ERROR", repr(exc))
                raise

        worker._plain_model_answer = _logged_plain
        worker.search_sig.connect(lambda pre: log("SEARCH", pre.get("query"), "results", len(pre.get("results") or []), "fallback", pre.get("fallback"), "attempts", pre.get("attempts")))
        worker.tools_sig.connect(lambda names: log("TOOLS", names))
        worker.step_sig.connect(lambda step: (steps.append(step), log("STEP", step.step_index, step.tool_name, "ok", step.ok, str(step.observation)[:350].replace("\n", " | "))))
        def _on_subagent_event(event):
            subagent_events.append(event)
            summary = {
                "type": event.get("type"),
                "ok": event.get("ok"),
                "text": event.get("text"),
                "result": event.get("result"),
                "error": event.get("error"),
            }
            log("EVENT", json.dumps(summary, ensure_ascii=False, default=str)[:1000].replace("\n", " | "))

        worker.subagent_sig.connect(_on_subagent_event)
        worker.done_sig.connect(results.append)
        worker.error_sig.connect(errors.append)
        started = time.monotonic()
        worker.run()
        log("WORKER_SECONDS", round(time.monotonic() - started, 1))
        if errors:
            log("WORKER_ERRORS", errors)
        if not results:
            log("NO_RESULT")
            return 3
        result = results[-1]
        log("RESULT_REASON", result.stopped_reason)
        log("RESULT_STRATEGY", getattr(result, "execution_strategy", ""))
        log("RESULT_ROUTE", getattr(result, "route_reason", ""))
        log("RESULT_DETAIL", getattr(result, "deliverable_detail", ""))
        log("RESULT_ANSWER", result.final_answer)
        log("DELEGATIONS", worker.loop.subagent_manager.delegation_count if worker.loop else -1)
        for name in ("data.json", "summarize.py", "README.md"):
            path = WORKSPACE / name
            log("FILE", name, path.exists(), path.stat().st_size if path.exists() else 0)
            if path.exists():
                log("FILE_CONTENT", name, path.read_text(encoding="utf-8", errors="replace")[:1400].replace("\n", " | "))
        backups = list((WORKSPACE / ".perchlm_backups").glob("*")) if (WORKSPACE / ".perchlm_backups").exists() else []
        log("BACKUPS", [p.name for p in backups])
        review_ok = any(
            event.get("type") == "finished"
            and event.get("ok")
            and str(event.get("result") or "").strip()
            for event in subagent_events
        )
        output_ok = any(
            step.tool_name == "run_python_file"
            and step.ok
            and "诺斯科娃" in str(step.observation)
            and "来源数量" in str(step.observation)
            for step in result.steps
        )
        log("REVIEW_OK", review_ok)
        log("OUTPUT_OK", output_ok)
        ok = (
            result.stopped_reason == "completed"
            and getattr(result, "execution_strategy", "") == "guided"
            and all((WORKSPACE / name).is_file() for name in ("data.json", "summarize.py", "README.md"))
            and any(s.tool_name == "run_python_file" and s.ok for s in result.steps)
            and int(worker.loop.subagent_manager.delegation_count or 0) >= 1
            and review_ok
            and output_ok
        )
        log("REAL_E2E_PASS", ok)
        log("SMOKE_ROOT", str(ROOT))
        return 0 if ok else 4
    except Exception as exc:
        import traceback
        traceback.print_exc()
        log("EXCEPTION", repr(exc))
        return 5
    finally:
        scheduler.stop()
        app.quit()


if __name__ == "__main__":
    raise SystemExit(main())
