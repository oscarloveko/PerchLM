"""v3.0.1 稳定性改造回归测试：上下文分层、长文阶段机、协议提取、文件验收门。"""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from perchlm.core.conversation_state import (
    LongTermMemoryStore,
    build_request_scope,
    extract_turn_constraints,
)
from perchlm.core.document_files import generate_document
from perchlm.core.response_contract import (
    LongformWorkflow,
    extract_deliverable_text,
    is_longform_request,
    looks_like_invalid_final,
    validate_final_answer,
    validate_generated_file,
)
from perchlm.core.tool_agent import LocalAgentModel, build_agent_loop
from perchlm.ui.pages.chat_page import ChatPage


ARTICLE = (
    "# 人类是否应该回应外星信号\n\n"
    + "人类是否应该回应外星信号，需要从科学风险、国际协作与公共讨论三个方面权衡。" * 40
)
BEIJING = (
    "# 北京演唱会总结\n\n"
    + "北京演唱会市场持续升温，场馆排期、票务规范与交通疏导是观众最关心的内容。" * 30
)
OLD_TOPIC = "人类是否应该回应外星信号"

RAW_TOOL_JSON = json.dumps(
    {
        "thought": "用户要一篇关于外星信号的文章，先调用 make_document",
        "tool_call": {
            "name": "make_document",
            "arguments": {"kind": "docx", "content": ARTICLE},
        },
    },
    ensure_ascii=False,
)


def _messages_for_scope() -> list[dict]:
    return [
        {"role": "user", "content": "写一篇关于人类是否应该回应外星信号的文章，要2000字 word版"},
        {"role": "assistant", "content": ARTICLE[:600]},
    ]


class TestConversationLayering(unittest.TestCase):
    def test_new_topic_does_not_inherit_old_constraints(self) -> None:
        scope = build_request_scope("总结一下北京演唱会的情况 做成word", _messages_for_scope())
        self.assertEqual(scope.topic, "北京演唱会")
        self.assertEqual(scope.min_chars, 0)
        self.assertEqual(scope.file_format, "docx")
        self.assertFalse(scope.history_allowed)
        self.assertNotIn("外星信号", scope.current_request)
        self.assertNotIn("2000", scope.current_request)
        self.assertEqual(scope.forbidden_topics, [])

    def test_explicit_follow_up_inherits_topic_and_requirements(self) -> None:
        scope = build_request_scope("重写一篇", _messages_for_scope())
        self.assertEqual(scope.topic, OLD_TOPIC)
        self.assertEqual(scope.min_chars, 2000)
        self.assertEqual(scope.file_format, "docx")
        self.assertTrue(scope.history_allowed)
        self.assertEqual(scope.turn_constraints.inherited_topic, OLD_TOPIC)
        self.assertIn("继承主题", scope.current_request)
        self.assertIn("不少于2000字", scope.current_request)

    def test_constraints_extract_explicit_local_and_search_policy(self) -> None:
        local = extract_turn_constraints("只根据我给的材料总结一下，不要联网")
        self.assertEqual(local.web_policy, "local_only")
        self.assertTrue(local.explicit_local)
        self.assertEqual(local.topic, "")

        search = extract_turn_constraints("帮我联网搜索一下北京演唱会的最新消息")
        self.assertEqual(search.web_policy, "search")

    def test_search_cleaning_drops_task_instructions_and_leftover_words(self) -> None:
        from perchlm.core.local_team import plan_agent_search
        from perchlm.core.search_rules import clean_search_query

        self.assertEqual(
            clean_search_query("写一篇关于人类是否应该回应外星信号的文章，要2000字 word版"),
            OLD_TOPIC,
        )
        self.assertEqual(
            plan_agent_search(
                "给我写一篇关于人类是否应该回应外星信号 一个查资料 一个写文章 要2000字 word版 "
                "检查2000字足够了再交付给我"
            )[0],
            OLD_TOPIC,
        )
        self.assertEqual(clean_search_query("总结一下北京演唱会的情况 做成word"), "北京演唱会")
        self.assertEqual(plan_agent_search("润色一下这段话：今天天气很好")[0], "")
        self.assertEqual(plan_agent_search("只根据我给的材料总结一下，不要联网")[0], "")

    def test_search_cleaning_keeps_he_yu_ji_inside_words(self) -> None:
        """v3.0.2 合并补丁：词首/词中的“和、与、及”是词的一部分，不能当独立连词删掉。"""
        from perchlm.core.search_rules import clean_search_query

        self.assertEqual(clean_search_query("写一篇关于和平发展的文章"), "和平发展")
        self.assertEqual(clean_search_query("写一篇关于和谐社会的作文"), "和谐社会")
        self.assertEqual(clean_search_query("以和平与发展为主题写一篇文章"), "以和平与发展为主题")
        self.assertIn("和平与发展", clean_search_query("以和平与发展为主题写一篇文章"))
        self.assertIn("与自然和谐相处", clean_search_query("写一篇关于与自然和谐相处的文章"))
        self.assertEqual(clean_search_query("写一篇关于AI与教育的文章"), "AI与教育")
        self.assertIn("北京和上海", clean_search_query("北京和上海的演唱会"))
        self.assertEqual(clean_search_query("北京 和 上海 的演唱会"), "北京 上海 演唱会")

    def test_char_caps_and_approximations_are_not_minimums(self) -> None:
        """v3.0.2 合并补丁：“不超过/以内/左右/大约”是上限或约数，不能当下限去逼模型续写。"""
        for text in (
            "不超过2000字的总结",
            "写一篇800字左右的作文",
            "字数控制在500字以内",
            "不要超过300字",
            "写一篇2000字左右的文章",
            "最多写1000字",
            "不得超过500字",
            "控制在800字以下",
            "写一篇大约800字的文章",
            "约2000字",
        ):
            with self.subTest(text=text):
                self.assertEqual(extract_turn_constraints(text).min_chars, 0)
        for text in ("不超过2000字的总结", "字数控制在500字以内", "不要超过300字"):
            topic = extract_turn_constraints(text).topic
            for leftover in ("不超过", "不要超过", "控制在", "以内", "左右"):
                self.assertNotIn(leftover, topic)
        # 约数要求去掉数字后不能只剩“约”这种碎片当搜索词/主题。
        from perchlm.core.search_rules import clean_search_query

        self.assertEqual(clean_search_query("帮我写一篇约2000字的文章"), "")
        self.assertEqual(clean_search_query("以大约500字介绍北京演唱会"), "介绍北京演唱会")
        self.assertEqual(extract_turn_constraints("帮我写一篇约2000字的文章").topic, "")

        self.assertEqual(extract_turn_constraints("不少于1000字").min_chars, 1000)
        self.assertEqual(extract_turn_constraints("要2000字").min_chars, 2000)
        self.assertEqual(extract_turn_constraints("不少于1000字，不超过2000字").min_chars, 1000)
        article = extract_turn_constraints("写一篇关于和平发展的文章，要2000字 word版")
        self.assertEqual(article.min_chars, 2000)
        self.assertEqual(article.topic, "和平发展")
        self.assertEqual(article.file_format, "docx")

        # 追问里本轮给了显式上限：不再继承旧下限，但主题/格式照常继承。
        capped = build_request_scope("重写一篇，不超过500字", _messages_for_scope())
        self.assertEqual(capped.min_chars, 0)
        self.assertEqual(capped.topic, OLD_TOPIC)
        self.assertEqual(capped.file_format, "docx")
        self.assertNotIn("不少于2000字", capped.current_request)

    def test_long_term_memory_requires_explicit_phrase(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = LongTermMemoryStore(Path(td) / "memory.json")
            self.assertIsNone(store.remember_explicit("今天天气怎么样"))
            self.assertIsNone(store.remember_explicit("写一篇关于外星信号的文章"))
            self.assertEqual(store.load(), [])

            item = store.remember_explicit("记住：以后写文章都用正式语气，结尾列参考来源")
            self.assertIsNotNone(item)
            self.assertEqual(item["scope"], "global")
            records = store.load()
            self.assertEqual(len(records), 1)
            self.assertIn("正式语气", records[0]["text"])

    def test_long_term_memory_view_delete_and_scope(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = LongTermMemoryStore(Path(td) / "memory.json")
            a = store.remember_explicit("长期记住：回答时先给结论")
            b = store.remember_explicit("以后都按这个：PPT 每页不超过 5 条要点", scope="project")
            self.assertIsNotNone(a)
            self.assertIsNotNone(b)
            self.assertEqual(len(store.load()), 2)
            self.assertEqual(len(store.active("global")), 1)
            self.assertEqual(len(store.active("project")), 2)
            self.assertEqual(len(store.for_request("任意新请求", scope="global")), 1)

            self.assertTrue(store.delete(a["id"]))
            self.assertFalse(store.delete(a["id"]))
            self.assertEqual([m["id"] for m in store.load()], [b["id"]])

    def test_long_term_memory_corrupt_file_is_tolerated(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "memory.json"
            path.write_text("{not json", encoding="utf-8")
            store = LongTermMemoryStore(path)
            self.assertEqual(store.load(), [])
            self.assertIn("长期记忆读取失败", store.last_error)

    def test_scope_injects_explicit_memory_into_current_request(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = LongTermMemoryStore(Path(td) / "memory.json")
            store.remember_explicit("记住：回答里不要用夸张语气")
            scope = build_request_scope("总结北京演唱会", [], memory_store=store)
            self.assertEqual(len(scope.long_term_memories), 1)
            self.assertIn("长期记忆", scope.current_request)
            self.assertIn("不要用夸张语气", scope.current_request)

            messages = ChatPage._with_scope_memories(
                [{"role": "system", "content": "base"}, {"role": "user", "content": "hi"}],
                scope,
            )
            self.assertEqual(messages[0]["content"], "base")
            joined = "\n".join(m["content"] for m in messages)
            self.assertIn("本轮约束", joined)
            self.assertIn("长期记忆", joined)


class TestProtocolExtractionAndValidation(unittest.TestCase):
    def test_extract_deliverable_text_from_raw_tool_call_json(self) -> None:
        text = extract_deliverable_text(RAW_TOOL_JSON)
        self.assertEqual(text, ARTICLE)
        self.assertNotIn("thought", text)
        self.assertNotIn("tool_call", text)

    def test_extract_handles_fenced_and_plain_content_json(self) -> None:
        fenced = "```json\n" + json.dumps({"content": "正文内容"}, ensure_ascii=False) + "\n```"
        self.assertEqual(extract_deliverable_text(fenced), "正文内容")
        plain = json.dumps({"content": "另一段正文"}, ensure_ascii=False)
        self.assertEqual(extract_deliverable_text(plain), "另一段正文")

    def test_extract_rejects_thought_only_json(self) -> None:
        raw = json.dumps({"thought": "只有思考，没有正文"}, ensure_ascii=False)
        self.assertEqual(extract_deliverable_text(raw), "")
        self.assertTrue(looks_like_invalid_final(raw))

    def test_validate_final_answer_topic_chars_and_old_topic(self) -> None:
        good = validate_final_answer(
            ARTICLE,
            expected_topic=OLD_TOPIC,
            forbidden_topics=[],
            min_chars=1000,
        )
        self.assertTrue(good.ok, good.issues)
        self.assertLessEqual(good.missing_chars, 0 + int(good.visible_chars * 0))

        wrong_topic = validate_final_answer(
            BEIJING,
            expected_topic=OLD_TOPIC,
            min_chars=0,
        )
        self.assertFalse(wrong_topic.ok)
        self.assertFalse(wrong_topic.topic_ok)

        old_topic_hit = validate_final_answer(
            BEIJING + "\n\n" + ARTICLE,
            expected_topic="北京演唱会",
            forbidden_topics=[OLD_TOPIC],
            min_chars=0,
        )
        self.assertFalse(old_topic_hit.ok)
        self.assertEqual(old_topic_hit.forbidden_topic_hit, OLD_TOPIC)

        too_short = validate_final_answer(
            "北京演唱会总结：全年演出场次明显增加，观演秩序良好。",
            expected_topic="北京演唱会",
            min_chars=500,
        )
        self.assertFalse(too_short.ok)
        self.assertTrue(any("未达到本轮要求" in item for item in too_short.issues))

        raw = validate_final_answer(RAW_TOOL_JSON, expected_topic=OLD_TOPIC, min_chars=100)
        self.assertTrue(raw.ok, raw.issues)
        self.assertNotIn("tool_call", extract_deliverable_text(RAW_TOOL_JSON))

    def test_validate_rejects_protocol_markers_and_error_text(self) -> None:
        self.assertFalse(validate_final_answer('{"thought":"x","tool_call":{}}').ok)
        self.assertFalse(validate_final_answer("模型调用失败，智能体已中止：HTTP 400").ok)
        self.assertFalse(validate_final_answer("模型重复调用同一个工具").ok)
        self.assertFalse(validate_final_answer("").ok)

    def test_extract_keeps_prose_that_mentions_protocol_fields(self) -> None:
        """v3.0.2 合并补丁：正文里解释/举例 thought、tool_call 字段时不能被当成协议输出吞成空串。"""
        prose = '这段 JSON 里 "thought" 字段表示思考过程，"content" 才是正文。下面我详细解释……'
        self.assertEqual(extract_deliverable_text(prose), prose)
        self.assertFalse(looks_like_invalid_final(prose))
        self.assertTrue(validate_final_answer(prose).ok)

        explaining = 'JSON 里的 "tool_call" 表示工具调用，"arguments" 是参数。\n\n' + ARTICLE
        self.assertEqual(extract_deliverable_text(explaining), explaining)
        self.assertFalse(looks_like_invalid_final(explaining))

        # 真正的协议输出（含代码围栏里的示例）仍只取正文；只有 thought 的仍拒绝。
        fenced = '例如：\n```json\n' + RAW_TOOL_JSON + '\n```\n以上是示例。'
        self.assertEqual(extract_deliverable_text(fenced), ARTICLE)
        self.assertEqual(extract_deliverable_text('{"thought":"x","content":"y"}'), "y")
        self.assertEqual(extract_deliverable_text('{"thought":"只有思考"}'), "")
        self.assertFalse(validate_final_answer('{"thought":"x","tool_call":{}}').ok)

    def test_longform_detection_for_report_verbs_and_digests(self) -> None:
        """v3.0.2 合并补丁：“报告一下/报告给我”是动词，不是长文；写周报/报告成果才是。"""
        for text in (
            "帮我查一下明天北京天气，然后报告给我",
            "报告一下这个季度的营收",
            "解释一下这段代码",
            "帮我写一段 Python 排序",
            "帮我写200字的朋友圈文案",
        ):
            with self.subTest(text=text):
                self.assertFalse(is_longform_request(text))
        for text in (
            "写一份周报",
            "写一份调研报告",
            "生成一份季度分析报告",
            "整理成报告",
            "给我一份报告",
            "写一篇关于外星信号的文章",
            "做个PPT介绍公司",
            "帮我写1000字以上的总结",
            "写一个2000字左右的演讲稿",
            "帮我写800字",
            "帮我查一下最新的2026北京演唱会信息并整理成报告",
        ):
            with self.subTest(text=text):
                self.assertTrue(is_longform_request(text))
        self.assertEqual(is_longform_request(""), False)


class TestLongformWorkflow(unittest.TestCase):
    def test_workflow_complete_with_raw_json_writer(self) -> None:
        calls: list[str] = []

        def writer(prompt: str, attempt: int) -> str:
            calls.append(prompt)
            return RAW_TOOL_JSON

        scope = build_request_scope("写一篇关于人类是否应该回应外星信号的文章，不少于1000字", [])
        workflow = LongformWorkflow(max_retries=1)
        result = workflow.run(
            "写一篇关于人类是否应该回应外星信号的文章，不少于1000字",
            outline_fn=lambda _req: "1. 风险 2. 协作 3. 结论",
            writer_fn=writer,
            scope=scope,
        )
        self.assertTrue(result.ok, result.issues)
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.content, ARTICLE)
        self.assertEqual([s.name for s in result.stages], list(LongformWorkflow.STAGES))
        self.assertTrue(all(s.ok for s in result.stages))
        self.assertIn("子模型提纲", calls[0])

    def test_workflow_retries_once_then_reports_validation_failure(self) -> None:
        attempts: list[int] = []

        def writer(_prompt: str, attempt: int) -> str:
            attempts.append(attempt)
            if attempt == 0:
                return json.dumps({"thought": "只有思考"}, ensure_ascii=False)
            return "太短了"

        scope = build_request_scope("写一篇关于人类是否应该回应外星信号的文章，不少于2000字", [])
        workflow = LongformWorkflow(max_retries=1)
        result = workflow.run(
            "写一篇关于人类是否应该回应外星信号的文章，不少于2000字",
            writer_fn=writer,
            scope=scope,
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.status, "validation_failed")
        self.assertEqual(attempts, [0, 1])
        write_stages = [s for s in result.stages if s.name == "write"]
        self.assertEqual(len(write_stages), 2)
        self.assertTrue(all(not s.ok for s in write_stages))
        self.assertEqual(write_stages[-1].attempts, 2)

    def test_workflow_rejects_old_topic_content(self) -> None:
        scope = build_request_scope("重写一篇", _messages_for_scope())
        # 继承后主题仍是外星信号，这里改成另一个主题以验证旧主题限制。
        other_scope = build_request_scope("总结一下北京演唱会的情况 做成word", _messages_for_scope())
        other_scope.forbidden_topics = [OLD_TOPIC]
        workflow = LongformWorkflow(max_retries=0)
        result = workflow.run(
            "总结一下北京演唱会的情况 做成word",
            writer_fn=lambda _p, _a: BEIJING + "\n\n" + ARTICLE,
            scope=other_scope,
        )
        self.assertFalse(result.ok)
        self.assertTrue(any("旧主题" in item for item in result.issues))
        self.assertTrue(scope.ok if isinstance(scope, bool) else True)

    def test_workflow_aborts_when_cancelled(self) -> None:
        event = threading.Event()
        event.set()
        workflow = LongformWorkflow(max_retries=1, cancel_event=event)
        result = workflow.run(
            "写一篇关于人类是否应该回应外星信号的文章，不少于1000字",
            writer_fn=lambda _p, _a: ARTICLE,
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.status, "aborted")
        self.assertEqual(result.content, "")


class TestDocumentAcceptanceGate(unittest.TestCase):
    def test_docx_extracts_json_content_and_opens(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out = Path(td)
            path = generate_document(
                RAW_TOOL_JSON,
                "docx",
                output_dir=out,
                expected_topic=OLD_TOPIC,
                forbidden_topics=["北京演唱会"],
                min_chars=1000,
            )
            self.assertTrue(path.exists())
            self.assertEqual(path.suffix, ".docx")
            text = validate_generated_file(path, expected_topic=OLD_TOPIC)
            self.assertTrue(text.ok, text.issues)
            from docx import Document

            doc = Document(str(path))
            full = "\n".join(p.text for p in doc.paragraphs)
            self.assertIn("外星信号", full)
            self.assertNotIn("tool_call", full)
            self.assertNotIn("用户要一篇关于外星信号的文章", full)
            self.assertFalse(any(p.name.startswith(".tmp") for p in out.iterdir()))

    def test_pptx_opens_and_contains_current_topic(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out = Path(td)
            content = (
                "# 北京演唱会总结\n\n"
                + "\n".join(f"- 第{i}项：北京演唱会票务与场馆安排持续优化。" for i in range(1, 12))
            )
            path = generate_document(
                content,
                "pptx",
                output_dir=out,
                expected_topic="北京演唱会",
                min_chars=0,
            )
            from pptx import Presentation

            prs = Presentation(str(path))
            self.assertGreaterEqual(len(prs.slides), 2)
            full = "\n".join(
                shape.text_frame.text
                for slide in prs.slides
                for shape in slide.shapes
                if getattr(shape, "has_text_frame", False)
            )
            self.assertIn("北京演唱会", full)

    def test_generate_document_rejects_invalid_content(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out = Path(td)
            with self.assertRaises(ValueError):
                generate_document(
                    json.dumps({"thought": "没有正文"}, ensure_ascii=False),
                    "docx",
                    output_dir=out,
                )
            with self.assertRaises(ValueError):
                generate_document(BEIJING, "docx", output_dir=out, expected_topic=OLD_TOPIC)
            with self.assertRaises(ValueError):
                generate_document(
                    BEIJING + "\n\n" + ARTICLE,
                    "docx",
                    output_dir=out,
                    expected_topic="北京演唱会",
                    forbidden_topics=[OLD_TOPIC],
                )
            with self.assertRaises(ValueError):
                generate_document("太短", "docx", output_dir=out, expected_topic="北京", min_chars=500)
            self.assertEqual(list(out.iterdir()), [])

    def test_generate_document_never_overwrites_previous_output(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out = Path(td)
            first = generate_document(ARTICLE, "docx", output_dir=out, expected_topic=OLD_TOPIC, min_chars=1000)
            second = generate_document(ARTICLE, "docx", output_dir=out, expected_topic=OLD_TOPIC, min_chars=1000)
            self.assertNotEqual(first, second)
            self.assertTrue(first.exists() and second.exists())
            self.assertFalse(any(p.name.endswith(".tmp.docx") for p in out.iterdir()))


class TestAgentProtocolHardening(unittest.TestCase):
    @staticmethod
    def _fake_response(content: str):
        class _Resp:
            def __init__(self, text: str) -> None:
                self.payload = json.dumps(
                    {"choices": [{"message": {"content": text}}]}, ensure_ascii=False
                ).encode("utf-8")

            def read(self) -> bytes:
                return self.payload

            def __enter__(self):
                return self

            def __exit__(self, *_exc):
                return False

        return _Resp(content)

    def test_local_agent_model_repairs_protocol_once(self) -> None:
        model = LocalAgentModel("http://127.0.0.1:11435/v1", "key", [], strict_json=True)
        responses = [
            self._fake_response("这不是 JSON"),
            self._fake_response(json.dumps({"thought": "修复后", "content": "最终正文"}, ensure_ascii=False)),
        ]
        with mock.patch("perchlm.core.tool_agent.urlopen", side_effect=responses) as mocked:
            parsed = model([{"role": "user", "content": "你好"}])
        self.assertEqual(mocked.call_count, 2)
        self.assertEqual(parsed["content"], "最终正文")

    def test_local_agent_model_strict_raises_after_repair_fails(self) -> None:
        model = LocalAgentModel("http://127.0.0.1:11435/v1", "key", [], strict_json=True)
        with mock.patch(
            "perchlm.core.tool_agent.urlopen",
            side_effect=[self._fake_response("不是 JSON"), self._fake_response("仍不是 JSON")],
        ):
            with self.assertRaises(ValueError) as ctx:
                model([{"role": "user", "content": "你好"}])
        self.assertIn("修复重试", str(ctx.exception))

    def test_non_strict_local_agent_model_keeps_plain_text_fallback(self) -> None:
        model = LocalAgentModel("http://127.0.0.1:11435/v1", "key", [], strict_json=False)
        with mock.patch(
            "perchlm.core.tool_agent.urlopen",
            side_effect=[self._fake_response("这不是 JSON"), self._fake_response("这不是 JSON")],
        ):
            parsed = model([{"role": "user", "content": "你好"}])
        self.assertEqual(parsed["content"], "这不是 JSON")

    def test_main_agent_loop_uses_strict_protocol_model(self) -> None:
        loop, _tools = build_agent_loop(None, "http://127.0.0.1:9/v1", "")
        self.assertTrue(loop.model_step_fn.strict_json)

    def test_chat_bad_final_detector(self) -> None:
        self.assertTrue(ChatPage._looks_like_agent_failure('{"thought":"只有思考"}'))
        self.assertTrue(ChatPage._looks_like_agent_failure("模型调用失败，智能体已中止：x"))
        self.assertFalse(ChatPage._looks_like_agent_failure(ARTICLE))
        # 含 arguments.content 原始 JSON 可被提取为正文，不按失败丢弃；只含 thought 才拒绝。
        self.assertFalse(ChatPage._looks_like_agent_failure(RAW_TOOL_JSON))
        self.assertEqual(extract_deliverable_text(RAW_TOOL_JSON), ARTICLE)


class TestDiagnostics(unittest.TestCase):
    def test_redact_hides_secrets_and_user_paths(self) -> None:
        from perchlm.core.diagnostics import redact_obj, redact_text

        raw = r"Authorization: Bearer abcdef123456 api_key=sk-1234567890 path=C:\Users\Alice\Documents\a.docx"
        cleaned = redact_text(raw)
        self.assertNotIn("abcdef123456", cleaned)
        self.assertNotIn("sk-1234567890", cleaned)
        self.assertNotIn("Alice", cleaned)
        self.assertIn(r"C:\Users\***", cleaned)
        self.assertEqual(redact_obj({"api_key": "secret-value", "x": "ok"})["api_key"], "***")

    def test_recorder_export_bundle(self) -> None:
        import zipfile

        from perchlm.core.diagnostics import RunRecorder, summarize_events

        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "runs.jsonl"
            recorder = RunRecorder(path, run_id="run_test")
            recorder.record("start", topic="外星信号", used_history=False, api_key="sk-1234567890")
            recorder.record("finish", stopped_reason="completed", final_chars=1200, elapsed_ms=12.5)
            events = recorder.load_recent()
            self.assertEqual(len(events), 2)
            self.assertNotIn("sk-1234567890", json.dumps(events, ensure_ascii=False))
            summary = summarize_events(events)
            self.assertEqual(summary["runs"], 1)
            self.assertEqual(summary["success_rate"], 1.0)

            bundle = Path(td) / "diag.zip"
            recorder.export_bundle(bundle)
            self.assertTrue(bundle.exists())
            with zipfile.ZipFile(bundle) as zf:
                names = zf.namelist()
                self.assertIn("summary.json", names)
                self.assertIn("runs.jsonl", names)
                self.assertNotIn("sk-1234567890", zf.read("runs.jsonl").decode("utf-8"))


if __name__ == "__main__":
    unittest.main()
