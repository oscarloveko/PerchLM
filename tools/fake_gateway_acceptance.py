"""验收用例 A–I 的可复现脚本（使用本地 fake OpenAI 网关，不访问外网）。

运行：py -3.12 tools/fake_gateway_acceptance.py
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import http.server
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QCoreApplication  # noqa: E402

from perchlm.core.conversation_state import build_request_scope, extract_turn_constraints  # noqa: E402
from perchlm.core.document_files import generate_document  # noqa: E402
from perchlm.core.local_team import plan_agent_search  # noqa: E402
from perchlm.core.response_contract import (  # noqa: E402
    extract_deliverable_text,
    validate_final_answer,
    validate_generated_file,
)
from perchlm.core.search_plan import plan_search  # noqa: E402
from perchlm.core.search_rules import clean_search_query, context_needs_previous  # noqa: E402
from perchlm.core.tool_agent import LocalAgentModel  # noqa: E402
from perchlm.ui.pages.extensions_page import _AgentWorker  # noqa: E402

OLD_TOPIC = "人类是否应该回应外星信号"
ARTICLE = (
    "# 人类是否应该回应外星信号\n\n"
    + "人类是否应该回应外星信号，需要从科学风险、国际协作与公共讨论三个方面权衡。" * 40
)
BEIJING = (
    "# 北京演唱会总结\n\n"
    + "北京演唱会市场持续升温，场馆排期、票务规范与交通疏导是观众最关心的内容。" * 30
)
RAW_TOOL_JSON = json.dumps(
    {
        "thought": "用户要一篇文章，先调用 make_document",
        "tool_call": {
            "name": "make_document",
            "arguments": {"kind": "docx", "content": ARTICLE},
        },
    },
    ensure_ascii=False,
)


class FakeGateway:
    """可切换模式的 OpenAI 兼容 /v1/chat/completions 假网关。"""

    def __init__(self) -> None:
        self.mode = "article"
        self.requests: list[dict] = []
        gateway = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):  # noqa: A002
                return

            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length).decode("utf-8", errors="ignore")
                try:
                    body = json.loads(raw or "{}")
                except Exception:
                    body = {}
                gateway.requests.append(body)
                if gateway.mode == "slow":
                    time.sleep(1.5)
                if gateway.mode == "http400":
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(b'{"error":{"message":"context length exceeded"}}')
                    return
                if gateway.mode == "raw_json":
                    content = RAW_TOOL_JSON
                elif gateway.mode == "repeat_tool":
                    content = json.dumps(
                        {
                            "thought": "再查一次",
                            "tool_call": {"name": "kb_search", "arguments": {"query": "x"}},
                        },
                        ensure_ascii=False,
                    )
                elif gateway.mode == "bad_json":
                    content = "这不是 JSON"
                else:
                    content = ARTICLE
                payload = {"choices": [{"message": {"role": "assistant", "content": content}}]}
                data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)


def run_worker(
    gateway: FakeGateway,
    prompt: str,
    scope=None,
    *,
    max_steps: int = 4,
) -> dict:
    worker = _AgentWorker(
        None,
        gateway.base_url,
        "test-key",
        prompt,
        max_steps,
        app_config=None,
        simple_subagent_model="",
        web_search_enabled=False,
        request_scope=scope,
    )
    captured: dict = {}
    worker.done_sig.connect(lambda result: captured.setdefault("result", result))
    worker.error_sig.connect(lambda error: captured.setdefault("error", str(error)))
    worker.run()
    return captured


def main() -> int:
    _app = QCoreApplication.instance() or QCoreApplication([])
    results: list[tuple[str, bool, str]] = []
    gateway = FakeGateway()

    def check(case: str, ok: bool, evidence: str) -> None:
        results.append((case, bool(ok), evidence))

    try:
        # A: 换新主题不继承上一轮 2000 字/外星信号
        history = [
            {"role": "user", "content": "写一篇关于人类是否应该回应外星信号的文章，要2000字 word版"},
            {"role": "assistant", "content": ARTICLE[:500]},
        ]
        scope_a = build_request_scope("总结一下北京演唱会的情况 做成word", history)
        search_a = plan_agent_search(scope_a.turn_constraints.topic or "总结一下北京演唱会的情况")[0]
        with tempfile.TemporaryDirectory() as td:
            path = generate_document(
                BEIJING,
                "docx",
                output_dir=Path(td),
                expected_topic=scope_a.topic,
                forbidden_topics=scope_a.forbidden_topics,
                min_chars=scope_a.min_chars,
            )
            text = validate_generated_file(path, expected_topic=scope_a.topic)
            from docx import Document

            doc_text = "\n".join(p.text for p in Document(str(path)).paragraphs)
        ok_a = (
            scope_a.topic == "北京演唱会"
            and search_a == "北京演唱会"
            and scope_a.min_chars == 0
            and not scope_a.history_allowed
            and "外星信号" not in scope_a.current_request
            and "2000" not in scope_a.current_request
            and text.ok
            and "北京演唱会" in doc_text
            and "外星信号" not in doc_text
            and "2000字" not in doc_text
        )
        check(
            "A 换主题不继承旧约束",
            ok_a,
            f"topic={scope_a.topic!r} search={search_a!r} min_chars={scope_a.min_chars} "
            f"history_allowed={scope_a.history_allowed} docx={path.name} doc_ok={text.ok}",
        )

        # B: 明确追问“重写一篇”继承主题/必要约束
        scope_b = build_request_scope("重写一篇", history)
        ok_b = (
            scope_b.topic == OLD_TOPIC
            and scope_b.min_chars == 2000
            and scope_b.file_format == "docx"
            and scope_b.history_allowed
            and context_needs_previous("重写一篇")
            and OLD_TOPIC in scope_b.current_request
            and "不少于2000字" in scope_b.current_request
        )
        check(
            "B 追问继承主题与要求",
            ok_b,
            f"topic={scope_b.topic!r} min_chars={scope_b.min_chars} fmt={scope_b.file_format} "
            f"history_allowed={scope_b.history_allowed} inherited={scope_b.turn_constraints.inherited_topic!r}",
        )

        # C: 长提示词只留主题搜索词
        long_goal = (
            "给我写一篇关于人类是否应该回应外星信号 一个查资料 一个写文章 要2000字 word版 "
            "检查2000字足够了再交付给我 你们两个自己分工"
        )
        cleaned = clean_search_query(long_goal)
        planned = plan_agent_search(long_goal)[0]
        forbidden_tokens = ["查资料", "写文章", "2000", "word", "交付", "分工", "子模型", "主模型"]
        ok_c = cleaned == OLD_TOPIC and planned == OLD_TOPIC and not any(
            token in cleaned for token in forbidden_tokens
        )
        check("C 搜索词清洗", ok_c, f"clean={cleaned!r} planned={planned!r}")

        # D/E/F: 联网/本地判别
        p_d = plan_search("润色一下这段话：今天天气很好")
        p_e = plan_search("只根据我给的材料总结一下，不要联网")
        p_f1 = plan_search("写一篇论文 生命 1000字")
        p_f2 = plan_search("写一篇关于生命意义的文章，要有观点和论证资料")
        ok_d = p_d.local_only is True and p_d.intent == "rewrite"
        ok_e = p_e.local_only is True and plan_agent_search("只根据我给的材料总结一下，不要联网")[0] == ""
        ok_f = p_f1.local_only is True and p_f2.need_search is True and p_f2.local_only is False
        check("D 润色=本地", ok_d, f"local_only={p_d.local_only} intent={p_d.intent}")
        check("E 不要联网=本地", ok_e, f"local_only={p_e.local_only} search_query={plan_agent_search('只根据我给的材料总结一下，不要联网')[0]!r}")
        check(
            "F 写作本地/研究型联网",
            ok_f,
            f"life_paper(local_only={p_f1.local_only}) research(policy_local_only={p_f2.local_only}, need_search={p_f2.need_search}, query={plan_agent_search('写一篇关于生命意义的文章，要有观点和论证资料')[0]!r})",
        )

        # G: fake 主模型返回 raw JSON tool_call -> 提取 content，生成 Word 无 thought/tool_call
        gateway.mode = "raw_json"
        scope_g = build_request_scope("写一篇关于人类是否应该回应外星信号的文章，不少于1000字 word版", [])
        out_g = run_worker(
            gateway,
            "写一篇关于人类是否应该回应外星信号的文章，不少于1000字 word版",
            scope=scope_g,
        )
        result_g = out_g.get("result")
        final_g = str(getattr(result_g, "final_answer", "") or "")
        with tempfile.TemporaryDirectory() as td:
            path_g = generate_document(
                final_g,
                "docx",
                output_dir=Path(td),
                expected_topic=scope_g.topic,
                min_chars=scope_g.min_chars,
            )
            from docx import Document

            doc_g_text = "\n".join(p.text for p in Document(str(path_g)).paragraphs)
        ok_g = (
            result_g is not None
            and getattr(result_g, "stopped_reason", "") == "completed"
            and final_g == ARTICLE
            and "tool_call" not in final_g
            and "用户要一篇文章" not in final_g
            and doc_g_text.count("人类是否应该回应外星信号") >= 1
            and "tool_call" not in doc_g_text
            and "用户要一篇文章" not in doc_g_text
        )
        check(
            "G raw JSON 提取正文并生成文件",
            ok_g,
            f"reason={getattr(result_g, 'stopped_reason', None)} final_len={len(final_g)} "
            f"has_thought={'用户要一篇文章' in final_g} docx={path_g.name}",
        )

        # G-2: 只有 thought 的 JSON 不能通过验收/不能生成文件
        thought_only = json.dumps({"thought": "只有思考没有正文"}, ensure_ascii=False)
        ok_g2 = extract_deliverable_text(thought_only) == "" and not validate_final_answer(
            thought_only, expected_topic=OLD_TOPIC
        ).ok
        try:
            with tempfile.TemporaryDirectory() as td:
                generate_document(thought_only, "docx", output_dir=Path(td))
            blocked = False
        except ValueError:
            blocked = True
        check("G2 仅 thought 的 JSON 被拒绝", ok_g2 and blocked, f"extracted={extract_deliverable_text(thought_only)!r} blocked={blocked}")

        # H1: HTTP 400 -> 明确 error 状态，不伪装 completed
        gateway.mode = "http400"
        out_h1 = run_worker(gateway, "帮我整理一下今天的待办事项", scope=build_request_scope("帮我整理一下今天的待办事项", []))
        result_h1 = out_h1.get("result")
        ok_h1 = (
            result_h1 is not None
            and getattr(result_h1, "stopped_reason", "") == "error"
            and "HTTP 400" in str(getattr(result_h1, "final_answer", ""))
        )
        check(
            "H1 HTTP 400 明确失败",
            ok_h1,
            f"reason={getattr(result_h1, 'stopped_reason', None)} final={str(getattr(result_h1, 'final_answer', ''))[:80]!r}",
        )

        # H2: 重复工具调用 -> repeated_tool_call 且不当作正文
        gateway.mode = "repeat_tool"
        out_h2 = run_worker(gateway, "帮我整理一下今天的待办事项", scope=build_request_scope("帮我整理一下今天的待办事项", []))
        result_h2 = out_h2.get("result")
        ok_h2 = (
            result_h2 is not None
            and getattr(result_h2, "stopped_reason", "") == "repeated_tool_call"
            and "重复" in str(getattr(result_h2, "final_answer", ""))
        )
        check(
            "H2 重复工具调用有界停止",
            ok_h2,
            f"reason={getattr(result_h2, 'stopped_reason', None)} final={str(getattr(result_h2, 'final_answer', ''))[:90]!r}",
        )

        # H3: 子模型失败 -> 长文阶段机记录 outline 失败但不阻断主模型写作
        gateway.mode = "article"
        worker_h3 = _AgentWorker(
            None,
            gateway.base_url,
            "test-key",
            "写一篇关于人类是否应该回应外星信号的文章，不少于1000字 word版",
            4,
            app_config=None,
            simple_subagent_model="",
            web_search_enabled=False,
            request_scope=build_request_scope("写一篇关于人类是否应该回应外星信号的文章，不少于1000字 word版", []),
        )
        worker_h3.loop = SimpleNamespace(
            subagent_manager=SimpleNamespace(
                delegate=lambda _args: {"ok": False, "error": "子模型启动失败（fake）"}
            ),
            abort=lambda: None,
        )
        result_h3 = worker_h3._run_longform_workflow({}, True)
        ok_h3 = (
            getattr(result_h3, "stopped_reason", "") == "completed"
            and getattr(result_h3, "final_answer", "") == ARTICLE
        )
        check(
            "H3 子模型失败不阻断主模型",
            ok_h3,
            f"reason={getattr(result_h3, 'stopped_reason', None)} final_len={len(str(getattr(result_h3, 'final_answer', '')))}",
        )

        # H4: 请求超时 -> TimeoutError（明确状态）
        gateway.mode = "slow"
        slow_model = LocalAgentModel(gateway.base_url, "test-key", [], timeout=0.3, strict_json=True)
        timed_out = False
        try:
            slow_model([{"role": "user", "content": "你好"}])
        except Exception as exc:  # noqa: BLE001
            timed_out = "timed out" in str(exc).lower() or isinstance(exc, TimeoutError)
        check("H4 请求超时明确失败", timed_out, f"timed_out={timed_out}")

        # I: 自动文件内容检查（docx / pptx 可打开、主题正确、无旧主题/思考过程）
        gateway.mode = "raw_json"
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td)
            docx_path = generate_document(
                ARTICLE,
                "docx",
                output_dir=out_dir,
                expected_topic=OLD_TOPIC,
                forbidden_topics=["北京演唱会"],
                min_chars=1000,
            )
            pptx_content = "# 北京演唱会总结\n\n" + "\n".join(
                f"- 第{i}项：北京演唱会票务与场馆安排持续优化。" for i in range(1, 12)
            )
            pptx_path = generate_document(
                pptx_content,
                "pptx",
                output_dir=out_dir,
                expected_topic="北京演唱会",
                min_chars=0,
            )
            check_docx = validate_generated_file(docx_path, expected_topic=OLD_TOPIC)
            check_pptx = validate_generated_file(pptx_path, expected_topic="北京演唱会")
            from docx import Document
            from pptx import Presentation

            docx_text = "\n".join(p.text for p in Document(str(docx_path)).paragraphs)
            prs = Presentation(str(pptx_path))
            pptx_text = "\n".join(
                shape.text_frame.text
                for slide in prs.slides
                for shape in slide.shapes
                if getattr(shape, "has_text_frame", False)
            )
        ok_i = (
            check_docx.ok
            and check_pptx.ok
            and "人类是否应该回应外星信号" in docx_text
            and "thought" not in docx_text
            and "tool_call" not in docx_text
            and "北京演唱会" in pptx_text
            and "外星信号" not in pptx_text
            and len(prs.slides) >= 2
        )
        check(
            "I 文件验收门",
            ok_i,
            f"docx_ok={check_docx.ok} pptx_ok={check_pptx.ok} pptx_slides={len(prs.slides)}",
        )
    finally:
        gateway.close()

    print("=" * 78)
    for case, ok, evidence in results:
        print(f"[{'PASS' if ok else 'FAIL'}] {case}")
        print(f"       {evidence}")
    failed = [c for c, ok, _ in results if not ok]
    print("=" * 78)
    print(f"SUMMARY: {len(results) - len(failed)}/{len(results)} PASS" + (f"; FAILED: {failed}" if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
