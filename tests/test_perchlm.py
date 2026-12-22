"""PerchLM 核心模块自动化单元测试套件。

覆盖：
1. 硬件检测与全部 6 条硬性阻断/告警规则（表 1）
2. NVIDIA 5 档（表 2）、AMD ROCm/DirectML、核显 iGPU 3 档分级推荐与双模型承载校验
3. HTTP Range 多分片断点续传、SHA256 校验、取消清理残片与分源独立代理
4. 推理后端格式兼容预检、端口占用检测与中文报错翻译引擎
5. 本地模型库增量索引、批量标签筛选与离线模型包导出
6. 内置对话 Markdown/TXT 导出、多模态图片编码与双模型并发流式中断
"""

from __future__ import annotations

import asyncio
import hashlib
import http.server
import json
import shutil
import socket
import socketserver
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path

from perchlm.core.attachments import read_text_attachment
from perchlm.core.chat import (
    BUILTIN_PROMPT_TEMPLATES,
    ChatMessage,
    ChatSession,
    DualModelArenaController,
    encode_image_for_openai,
    split_think_tags,
)
from perchlm.core.downloader import (
    DownloadStatus,
    DownloadTask,
    ModelDownloadManager,
    ModelSource,
    ProxyConfig,
)
from perchlm.core.hardware import (
    AlertSeverity,
    DiskInfo,
    DiskType,
    GpuInfo,
    GpuVendor,
    HardwareProfile,
    HardwareRecommendationEngine,
)
from perchlm.core.inference import (
    BackendType,
    ErrorTranslator,
    InferenceLaunchConfig,
    InferenceScheduler,
    ModelFormat,
    adapt_card_to_runtime_backend,
    find_mmproj_for_model,
    looks_like_vision_model,
    parse_llama_devices,
    preferred_llama_backend,
    vision_support_status,
)
from perchlm.core.repository import LocalModelRepository
from perchlm.core.classifier import (
    BASELINE_EXAMPLES,
    EVAL_SAMPLES,
    TIER_CONFIG,
    UNIVERSAL_ANSWER_RULES,
    FewShotExample,
    ParsedClassification,
    UserFewShotStore,
    apply_action_template,
    build_classifier_messages,
    build_thought_messages,
    is_reasoning_model,
    parse_classification,
    parse_model_tier,
    route_classification,
    tier_config,
)
from perchlm.core.websearch import (
    WebSearchResult,
    answer_uses_search_results,
    answer_uses_sources,
    attach_search_context,
    build_search_context,
    build_search_failure_context,
    build_search_query,
    looks_like_factual_query,
    normalize_search_query,
    parse_baidu_html,
    parse_bing_rss,
    parse_so360_html,
)


class _RangeRequestHandler(http.server.BaseHTTPRequestHandler):
    payload: bytes = b""

    def log_message(self, format, *args):  # noqa: A002
        return

    def do_HEAD(self):  # noqa: N802
        self.send_response(200)
        self.send_header("Content-Length", str(len(self.payload)))
        self.send_header("Accept-Ranges", "bytes")
        self.end_headers()

    def do_GET(self):  # noqa: N802
        rng = self.headers.get("Range")
        if rng and rng.startswith("bytes="):
            s_str, e_str = rng.replace("bytes=", "").split("-", 1)
            start = int(s_str)
            end = int(e_str) if e_str else len(self.payload) - 1
            chunk = self.payload[start : end + 1]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(self.payload)}")
            self.send_header("Content-Length", str(len(chunk)))
            self.end_headers()
            self.wfile.write(chunk)
        else:
            self.send_response(200)
            self.send_header("Content-Length", str(len(self.payload)))
            self.end_headers()
            self.wfile.write(self.payload)


class TestHardwareRules(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = HardwareRecommendationEngine()

    def test_nvidia_24gb_tier(self) -> None:
        profile = HardwareProfile(
            os_name="Windows",
            os_version="11",
            cpu_model="i9-14900K",
            cpu_physical_cores=24,
            cpu_logical_threads=32,
            total_ram_gb=64.0,
            free_ram_gb=48.0,
            gpus=[
                GpuInfo(
                    index=0,
                    name="RTX 4090",
                    vendor=GpuVendor.NVIDIA,
                    is_dedicated=True,
                    total_vram_gb=24.0,
                    free_vram_gb=24.0,
                    driver_version="560.94",
                    cuda_available=True,
                )
            ],
            disks=[DiskInfo("D:\\", free_gb=500.0, total_gb=1000.0, disk_type=DiskType.NVME)],
        )
        card = self.engine.recommend(profile)
        self.assertEqual(card.param_range, "1B-14B")
        self.assertEqual(card.backend_priority[0], "vLLM")
        self.assertEqual(card.max_context, 32768)
        self.assertEqual(len(card.alerts), 0)

    def test_hard_rules_block_and_warnings(self) -> None:
        profile = HardwareProfile(
            os_name="Windows",
            os_version="10",
            cpu_model="i5-10400",
            cpu_physical_cores=6,
            cpu_logical_threads=12,
            total_ram_gb=16.0,
            free_ram_gb=3.2,  # 触发规则 5: < 4GB
            gpus=[
                GpuInfo(
                    index=0,
                    name="GTX 1660",
                    vendor=GpuVendor.NVIDIA,
                    is_dedicated=True,
                    total_vram_gb=6.0,
                    free_vram_gb=4.0,
                    driver_version="510.10",  # 触发规则 4: 驱动过低
                    cuda_available=False,
                )
            ],
            disks=[DiskInfo("E:\\", free_gb=5.0, total_gb=500.0, disk_type=DiskType.HDD)],  # 规则 3: HDD
        )
        alerts = self.engine.evaluate_hard_rules(
            profile,
            estimated_download_gb=8.5,  # 规则 1: 空间不足阻断
            estimated_model_load_gb=9.0,  # 规则 2: OOM + 规则 6: RAM > 90%
            estimated_kv_cache_gb=1.0,
        )
        codes = {a.code for a in alerts}
        self.assertIn("DISK_SPACE_INSUFFICIENT", codes)
        self.assertIn("LIKELY_OOM", codes)
        self.assertIn("HDD_STORAGE_WARNING", codes)
        self.assertIn("NVIDIA_DRIVER_TOO_OLD", codes)
        self.assertIn("LOW_SYSTEM_RAM", codes)
        self.assertIn("RAM_PRESSURE_OVER_90", codes)
        disk_alert = next(a for a in alerts if a.code == "DISK_SPACE_INSUFFICIENT")
        self.assertEqual(disk_alert.severity, AlertSeverity.BLOCK)
        self.assertFalse(disk_alert.allow_force)

    def test_igpu_low_ram_and_amd_directml(self) -> None:
        igpu_profile = HardwareProfile(
            os_name="Windows", os_version="11", cpu_model="i5", cpu_physical_cores=4,
            cpu_logical_threads=8, total_ram_gb=8.0, free_ram_gb=5.2,
            gpus=[GpuInfo(0, "Intel UHD", GpuVendor.INTEL, False, 0.0, 0.0)],
        )
        card = self.engine.recommend(igpu_profile)
        self.assertFalse(card.can_run_local_llm)
        self.assertTrue(any(a.code == "IGPU_LOW_RAM" for a in card.alerts))

        amd_profile = HardwareProfile(
            os_name="Windows", os_version="11", cpu_model="R7", cpu_physical_cores=8,
            cpu_logical_threads=16, total_ram_gb=32.0, free_ram_gb=20.0,
            gpus=[GpuInfo(0, "RX 7800 XT", GpuVendor.AMD, True, 16.0, 14.0, rocm_available=False, directml_available=True)],
        )
        amd_card = self.engine.recommend(amd_profile)
        self.assertEqual(amd_card.param_range, "1B-14B")
        self.assertEqual(amd_card.max_context, 4096)


class TestDownloaderAndProxy(unittest.TestCase):
    def test_per_source_proxy_isolation(self) -> None:
        cfg = ProxyConfig(
            global_enabled=True,
            global_proxy="http://127.0.0.1:1080",
            per_source_proxy={
                ModelSource.HUGGINGFACE: "http://127.0.0.1:7890",
                ModelSource.MODELSCOPE: "",  # 魔搭走直连
            },
        )
        self.assertEqual(cfg.resolve_proxy(ModelSource.HUGGINGFACE), "http://127.0.0.1:7890")
        self.assertIsNone(cfg.resolve_proxy(ModelSource.MODELSCOPE))
        self.assertEqual(cfg.resolve_proxy(ModelSource.CUSTOM), "http://127.0.0.1:1080")

    def test_multichunk_download_and_sha256(self) -> None:
        payload = (b"PerchLM-GGUF-Chunk-Data-0123456789" * 4000)
        expected_sha = hashlib.sha256(payload).hexdigest()

        class _Handler(_RangeRequestHandler):
            pass

        _Handler.payload = payload
        with socketserver.TCPServer(("127.0.0.1", 0), _Handler) as httpd:
            port = httpd.server_address[1]
            t = threading.Thread(target=httpd.serve_forever, daemon=True)
            t.start()
            try:
                with tempfile.TemporaryDirectory() as td:
                    mgr = ModelDownloadManager(
                        root_dir=Path(td),
                        chunks_per_task=4,
                        chunk_size_bytes=32 * 1024,
                    )
                    task = DownloadTask(
                        task_id="t1",
                        url=f"http://127.0.0.1:{port}/qwen2.5-7b-q4_k_m.gguf",
                        source=ModelSource.MODELSCOPE,
                        author="Qwen",
                        model_name="Qwen2.5-7B-Instruct",
                        quant_version="Q4_K_M",
                        filename="qwen2.5-7b-q4_k_m.gguf",
                        expected_sha256=expected_sha,
                    )
                    out_file = asyncio.run(mgr.download_task(task))
                    self.assertTrue(out_file.exists())
                    self.assertEqual(out_file.read_bytes(), payload)
                    self.assertEqual(task.status, DownloadStatus.COMPLETED)
                    self.assertFalse(mgr._temp_dir(task).exists())
            finally:
                httpd.shutdown()


    def test_download_target_sanitizes_filename(self) -> None:
        task = DownloadTask(
            task_id="t-path",
            url="http://example.com/model.gguf?token=abc",
            source=ModelSource.CUSTOM,
            author="A/B",
            model_name="My:Model",
            quant_version="Q4_K_M",
            filename="..\\..\\evil.gguf?token=abc",
        )
        with tempfile.TemporaryDirectory() as td:
            target = task.target_path(Path(td))
            self.assertTrue(target.is_relative_to(Path(td)))
            self.assertNotIn("..", target.parts)
            self.assertEqual(target.name, "evil.gguf")

    def test_checksum_mismatch_removes_corrupt_file(self) -> None:
        payload = b"PerchLM-bad-hash-0123456789" * 1500

        class _Handler(_RangeRequestHandler):
            pass

        _Handler.payload = payload
        with socketserver.TCPServer(("127.0.0.1", 0), _Handler) as httpd:
            port = httpd.server_address[1]
            t = threading.Thread(target=httpd.serve_forever, daemon=True)
            t.start()
            try:
                with tempfile.TemporaryDirectory() as td:
                    mgr = ModelDownloadManager(
                        root_dir=Path(td), chunks_per_task=2, chunk_size_bytes=16 * 1024
                    )
                    task = DownloadTask(
                        task_id="badsha",
                        url=f"http://127.0.0.1:{port}/broken.gguf",
                        source=ModelSource.CUSTOM,
                        author="A",
                        model_name="Broken",
                        quant_version="Q4_K_M",
                        filename="broken.gguf",
                        expected_sha256="0" * 64,
                    )
                    with self.assertRaises(ValueError):
                        asyncio.run(mgr.download_task(task))
                    self.assertEqual(task.status, DownloadStatus.FAILED)
                    self.assertFalse(task.target_path(Path(td)).exists())
            finally:
                httpd.shutdown()

    def test_missing_parts_self_heal_and_cancel_is_clean(self) -> None:
        """分片目录被清理/丢失时应自动补齐；取消下载不应抛 FileNotFoundError。"""
        payload = b"PerchLM-resume-test-0123456789" * 22000
        expected_sha = hashlib.sha256(payload).hexdigest()

        class SlowHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002
                return

            def do_HEAD(self):  # noqa: N802
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Accept-Ranges", "bytes")
                self.end_headers()

            def do_GET(self):  # noqa: N802
                rng = self.headers.get("Range")
                if rng and rng.startswith("bytes="):
                    s_str, e_str = rng.replace("bytes=", "").split("-", 1)
                    start = int(s_str)
                    end = int(e_str) if e_str else len(payload) - 1
                    chunk = payload[start : end + 1]
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {start}-{end}/{len(payload)}")
                else:
                    chunk = payload
                    self.send_response(200)
                self.send_header("Content-Length", str(len(chunk)))
                self.end_headers()
                try:
                    for i in range(0, len(chunk), 16384):
                        self.wfile.write(chunk[i : i + 16384])
                        time.sleep(0.02)
                except OSError:
                    pass

        with socketserver.TCPServer(("127.0.0.1", 0), SlowHandler) as httpd:
            port = httpd.server_address[1]
            t = threading.Thread(target=httpd.serve_forever, daemon=True)
            t.start()
            try:
                with tempfile.TemporaryDirectory() as td:
                    mgr = ModelDownloadManager(
                        root_dir=Path(td), chunks_per_task=4, chunk_size_bytes=32 * 1024
                    )
                    task = DownloadTask(
                        task_id="cancel1",
                        url=f"http://127.0.0.1:{port}/model.gguf",
                        source=ModelSource.CUSTOM,
                        author="A",
                        model_name="M",
                        quant_version="Q4_K_M",
                        filename="model.gguf",
                        expected_sha256=expected_sha,
                    )

                    async def _cancel_scenario():
                        d = asyncio.create_task(mgr.download_task(task))
                        await asyncio.sleep(0.05)
                        mgr.cancel(task.task_id)
                        with self.assertRaises(asyncio.CancelledError):
                            await d

                    asyncio.run(_cancel_scenario())
                    self.assertEqual(task.status, DownloadStatus.CANCELLED)
                    self.assertFalse(mgr._temp_dir(task).exists())

                    task2 = DownloadTask(
                        task_id="resume1",
                        url=f"http://127.0.0.1:{port}/model2.gguf",
                        source=ModelSource.CUSTOM,
                        author="A",
                        model_name="M2",
                        quant_version="Q4_K_M",
                        filename="model2.gguf",
                        expected_sha256=expected_sha,
                    )

                    async def _missing_parts_scenario():
                        d = asyncio.create_task(mgr.download_task(task2))
                        await asyncio.sleep(0.06)
                        # 模拟外部清理/杀毒软件删除分片目录
                        shutil.rmtree(mgr._temp_dir(task2), ignore_errors=True)
                        return await d

                    out = asyncio.run(_missing_parts_scenario())
                    self.assertEqual(task2.status, DownloadStatus.COMPLETED)
                    self.assertEqual(out.read_bytes(), payload)
            finally:
                httpd.shutdown()


class TestWebSearch(unittest.TestCase):
    def test_parse_bing_rss_and_attach_context(self) -> None:
        xml = (
            b'<?xml version="1.0" encoding="utf-8"?>'
            b"<rss><channel><item><title><![CDATA[Test &amp; Title]]></title>"
            b"<link>https://example.com/a</link>"
            b"<description><![CDATA[<b>Snippet</b> &amp; details]]></description></item>"
            b"<item><title>Second</title><link>https://example.com/b</link>"
            b"<description>Desc 2</description></item></channel></rss>"
        )
        results = parse_bing_rss(xml, max_results=5)
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0].title, "Test & Title")
        self.assertEqual(results[0].url, "https://example.com/a")
        self.assertIn("Snippet & details", results[0].snippet)

        context = build_search_context("今天天气", results)
        self.assertIn("[1] Test & Title", context)
        self.assertIn("https://example.com/a", context)
        self.assertNotIn("根据你自己的知识", context)
        self.assertIn("只能依据这些结果回答", context)
        self.assertIn("联网搜索没有找到可靠信息", context)
        self.assertIn("不要混入", context)
        self.assertIn("合并成一个条目", context)
        self.assertNotIn("先说明存在同名歧义", context)

        messages = [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": [{"type": "text", "text": "今天天气"}, {"type": "image_url", "image_url": {"url": "data:"}}]},
        ]
        attach_search_context(messages, context)
        self.assertIn("今天天气", messages[-1]["content"][0]["text"])
        self.assertIn("Test & Title", messages[-1]["content"][0]["text"])

        self.assertEqual(normalize_search_query("红烧肉怎么做？"), "红烧肉")
        self.assertEqual(normalize_search_query("北京这两天气"), "北京 天气")
        self.assertEqual(normalize_search_query("北京这两天天气怎么样？"), "北京 天气")
        self.assertEqual(normalize_search_query("北京今天天气"), "北京今天 天气")
        self.assertTrue(answer_uses_sources("做法如下[1]", 2))
        self.assertFalse(answer_uses_sources("做法如下[5]", 2))
        self.assertFalse(answer_uses_sources("做法如下", 2))
        srcs = [WebSearchResult("红烧肉的做法", "https://example.com", "五花肉切块后凉水下锅，烧炖时使用开水，小火慢炖至软烂。")]
        self.assertTrue(answer_uses_search_results("五花肉切块后凉水下锅，烧炖时使用开水，小火慢炖至软烂。", srcs))
        self.assertTrue(answer_uses_search_results("根据联网资料，今天晴。", srcs))
        self.assertFalse(answer_uses_search_results("星巴克是一家咖啡连锁店。", srcs))

    def test_web_toggle_force_and_followup_search_query(self) -> None:
        self.assertTrue(looks_like_factual_query("介绍一下王玉栋"))
        self.assertTrue(looks_like_factual_query("成立时间错了啊"))
        self.assertFalse(looks_like_factual_query("你现在能联网吗"))
        self.assertFalse(looks_like_factual_query("帮我写一段 Python 排序"))
        self.assertEqual(normalize_search_query("介绍一下王玉栋"), "王玉栋")
        self.assertEqual(
            build_search_query("介绍一下王玉栋", "介绍一下漯河国际教育学园"),
            "王玉栋",
        )
        follow_up = build_search_query("成立时间错了啊", "介绍一下漯河国际教育学园")
        self.assertIn("漯河国际教育学园", follow_up)
        self.assertIn("成立时间", follow_up)
        failure = build_search_failure_context("网络错误")
        self.assertIn("联网搜索没有找到可靠信息", failure)
        self.assertIn("不要用训练数据", failure)

    def test_parse_so360_results(self) -> None:
        markup = (
            '<ul><li class="res-list" data-result-type="normal" data-result-pos="2">'
            '<h3 class="res-title "><a href="https://www.so.com/link?m=abc" '
            'data-mdurl="https://beijing.douban.com/events/future-1003" target="_blank">'
            "北京近期<em>演唱会</em>活动_豆瓣</a></h3>"
            '<p class="res-desc"><span class="gray">2026年12月11日</span>'
            "<span data-result-summary>李常超非同寻常2.0演唱会-北京2027年01月16日。</span></p></li>"
            '<li class="res-list"><div>没有标题的推荐块</div></li>'
            '<li class="res-list"><h3 class="res-title"><a href="https://www.so.com/link?m=def" '
            'data-mdurl="https://bj.bendibao.com/xiuxian/bjyanchanghui/">北京演唱会-本地宝</a></h3>'
            '<p class="res-desc">北京演唱会时间表、门票和地点。</p></li></ul>'
        )
        results = parse_so360_html(markup, max_results=5)
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0].title, "北京近期演唱会活动_豆瓣")
        self.assertEqual(results[0].url, "https://beijing.douban.com/events/future-1003")
        self.assertIn("李常超", results[0].snippet)
        self.assertEqual(results[1].url, "https://bj.bendibao.com/xiuxian/bjyanchanghui/")

        unsafe = (
            '<ul><li class="res-list"><h3 class="res-title">'
            '<a href="javascript:alert(1)" data-mdurl="javascript:alert(1)">恶意链接</a>'
            "</h3></li></ul>"
        )
        self.assertEqual(parse_so360_html(unsafe, max_results=5), [])

    def test_parse_baidu_fallback(self) -> None:
        markup = (
            '<h3><a href="https://www.baidu.com/link?url=abc">北京<em>演唱会</em>-本地宝</a></h3>'
            '<h3><a href="https://example.com/ad">广告</a></h3>'
            '<h3>没有链接的提示</h3>'
            '<h3><a href="https://www.baidu.com/link?url=def">第二场演出</a></h3>'
        )
        results = parse_baidu_html(markup, max_results=5)
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0].title, "北京演唱会-本地宝")
        self.assertEqual(results[0].url, "https://www.baidu.com/link?url=abc")
        self.assertEqual(results[1].title, "第二场演出")


class TestClassificationDispatch(unittest.TestCase):
    def test_parse_validate_and_routes(self) -> None:
        parsed = parse_classification(
            '{"need_search": true, "casual": false, "confidence": 0.95, "reason": "实时天气"}'
        )
        self.assertTrue(parsed.valid)
        high = route_classification(parsed, "今天北京天气", "small")
        self.assertEqual(high.action, "qa_with_search")
        self.assertEqual(high.source, "classifier")
        self.assertTrue(high.need_search)

        medium_parsed = ParsedClassification(
            valid=True, need_search=True, casual=False, confidence=0.6, reason="可能"
        )
        medium = route_classification(medium_parsed, "今天北京天气", "small")
        self.assertEqual(medium.source, "conservative")
        self.assertFalse(medium.need_search)
        self.assertEqual(medium.action, "qa")

        low_parsed = ParsedClassification(
            valid=True, need_search=False, casual=False, confidence=0.2, reason="不确定"
        )
        low = route_classification(low_parsed, "随便", "small")
        self.assertEqual(low.action, "clarify")
        self.assertEqual(low.source, "fallback")

        invalid = route_classification(ParsedClassification(valid=False, error="JSON 字段缺失"), "你好", "small")
        self.assertEqual(invalid.action, "clarify")
        self.assertEqual(invalid.source, "fallback")

        contradiction = route_classification(
            ParsedClassification(valid=True, need_search=True, casual=True, confidence=0.95, reason="x"),
            "牛来",
            "small",
        )
        self.assertFalse(contradiction.need_search)
        self.assertTrue(contradiction.corrected)
        self.assertIn(contradiction.action, ("casual_chat", "complain"))

        complaint = route_classification(
            ParsedClassification(valid=True, need_search=False, casual=True, confidence=0.9, reason="吐槽"),
            "这软件也太卡了",
            "small",
        )
        self.assertEqual(complaint.action, "complain")

        for bad in (
            "",
            "not json",
            '{"need_search":true,"casual":false,"confidence":0.9}',
            '{"need_search":"yes","casual":false,"confidence":0.9,"reason":"x"}',
            '{"need_search":true,"casual":false,"confidence":1.2,"reason":"x"}',
            '{"need_search":true,"casual":false,"confidence":0.9,"reason":"x","extra":1}',
            '{"need_search":true,"casual":false,"confidence":0.9,"reason":"' + "x" * 41 + '"}',
        ):
            self.assertFalse(parse_classification(bad).valid, bad)

        self.assertEqual(parse_model_tier("qwen2.5-1.5b-instruct-q4_k_m.gguf"), "small")
        self.assertEqual(parse_model_tier("qwen2.5-7b-instruct"), "medium")
        self.assertEqual(parse_model_tier("llama-3.1-70b"), "large")
        self.assertEqual(parse_model_tier(""), "medium")
        self.assertEqual(TIER_CONFIG["small"].max_user_examples, 2)
        self.assertEqual(TIER_CONFIG["medium"].max_user_examples, 3)
        self.assertEqual(TIER_CONFIG["large"].max_user_examples, 4)

    def test_feedback_store_v2_and_prompt(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "user_fewshot.json"
            store = UserFewShotStore(path, max_entries=3)
            self.assertEqual(store.add_or_update("牛来", False, True), "added")
            self.assertEqual(store.add_or_update("牛来 ", False, True, "随口整活"), "updated")
            self.assertEqual(len(store.records), 1)
            self.assertEqual(store.records[0].text, "牛来")
            self.assertTrue(store.records[0].casual)
            self.assertFalse(store.records[0].need_search)
            self.assertEqual(store.records[0].note, "随口整活")

            for i in range(4):
                store.add_or_update(f"测试问题{i}", False, False)
            self.assertEqual(len(store.records), 3)
            self.assertNotIn("牛来", [r.text for r in store.records])

            store2 = UserFewShotStore(path, max_entries=3)
            self.assertEqual(len(store2.records), 3)
            store2.add_or_update("今天天气如何", True, False)
            rec = next(r for r in store2.records if r.text == "今天天气如何")
            before = rec.hit_count
            selected = store2.select_examples("今天天气如何", max_n=1)
            self.assertEqual(selected[0].text, "今天天气如何")
            self.assertEqual(selected[0].hit_count, before + 1)
            raw = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(raw["version"], 2)
            self.assertEqual(
                set(raw["records"][0].keys()),
                {"id", "text", "need_search", "casual", "note", "created_at", "hit_count"},
            )

            messages = build_classifier_messages(
                "牛来",
                [FewShotExample(id="1", text="牛来", need_search=False, casual=True)],
                baseline_limit=7,
            )
            self.assertEqual(messages[0]["role"], "system")
            self.assertEqual(messages[-1]["role"], "user")
            self.assertIn("牛来", messages[0]["content"])
            self.assertIn("牛来", messages[-1]["content"])

            combos = {(out["need_search"], out["casual"]) for _, out in BASELINE_EXAMPLES}
            self.assertIn((True, False), combos)
            self.assertIn((False, True), combos)
            self.assertIn((False, False), combos)
            self.assertTrue(any(q == "牛来" for q, _ in BASELINE_EXAMPLES))
            self.assertEqual(len(EVAL_SAMPLES), 14)

            msgs = [{"role": "system", "content": "base"}, {"role": "user", "content": "你好"}]
            apply_action_template(msgs, "casual_chat", "base")
            self.assertNotIn("base", msgs[0]["content"])
            self.assertIn("不要强行解释", UNIVERSAL_ANSWER_RULES)

    def test_split_think_tags_and_reasoning_models(self) -> None:
        reasoning, answer = split_think_tags("先想一下。<think>需要实时资料，先搜索。</think>正式回答。")
        self.assertEqual(reasoning, "需要实时资料，先搜索。")
        self.assertEqual(answer, "先想一下。正式回答。")
        reasoning, answer = split_think_tags("<think>还没闭合的思考")
        self.assertEqual(reasoning, "还没闭合的思考")
        self.assertEqual(answer, "")
        reasoning, answer = split_think_tags("A<think>一</think>B<think>二</think>C")
        self.assertEqual(reasoning, "一二")
        self.assertEqual(answer, "ABC")
        self.assertFalse(is_reasoning_model("qwen2.5-1.5b-instruct-q4_k_m.gguf"))
        self.assertTrue(is_reasoning_model("DeepSeek-R1-Distill-Qwen-7B-Q4_K_M.gguf"))
        self.assertTrue(is_reasoning_model("Qwen3-8B-Q4_K_M.gguf"))
        self.assertTrue(is_reasoning_model("qwq-32b-q4.gguf"))

        thought = build_thought_messages("牛来", "casual_chat", False, True, "短句口语整活")
        self.assertEqual(thought[0]["role"], "system")
        self.assertIn("牛来", thought[0]["content"])
        self.assertIn("action=casual_chat", thought[0]["content"])
        self.assertIn("只输出“思考：...”", thought[0]["content"])


class TestThinkingStream(unittest.TestCase):
    def test_sse_splits_reasoning_and_answer(self) -> None:
        from perchlm.ui.pages.chat_page import _SseChatWorker

        chunks = [
            {"choices": [{"delta": {"content": "先<thi"}}]},
            {"choices": [{"delta": {"content": "nk>这里想一想</think>答案"}}]},
            {"choices": [{"delta": {"content": "ABC"}}]},
            {"choices": [{"delta": {"reasoning_content": "补充思考"}}]},
            {"choices": [{"delta": {"content": "DEF"}}]},
            {
                "choices": [{"delta": {}, "finish_reason": "stop"}],
                "timings": {
                    "cache_n": 27,
                    "prompt_n": 1,
                    "predicted_n": 3,
                    "predicted_per_second": 50.0,
                },
            },
        ]

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002
                return

            def do_POST(self):  # noqa: N802
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for chunk in chunks:
                    payload = "data: " + json.dumps(chunk, ensure_ascii=False) + "\n\n"
                    self.wfile.write(payload.encode("utf-8"))
                    self.wfile.flush()
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            worker = _SseChatWorker(
                f"http://127.0.0.1:{server.server_address[1]}/v1/chat/completions",
                "test-key",
                {"model": "local", "stream": True},
            )
            tokens: list = []
            reasoning: list = []
            errors: list = []
            worker.token_sig.connect(tokens.append)
            worker.reasoning_sig.connect(reasoning.append)
            worker.error_sig.connect(errors.append)
            worker.run()
            self.assertEqual(errors, [], "SSE worker emitted error")
            self.assertEqual("".join(tokens), "先答案ABCDEF")
            self.assertEqual("".join(reasoning), "这里想一想补充思考")
            self.assertEqual(worker.metrics["cache_hit_tokens"], 27)
            self.assertEqual(worker.metrics["prompt_tokens"], 28)
            self.assertEqual(worker.metrics["generated_tokens"], 3)
            self.assertEqual(worker.metrics["tokens_per_second"], 50.0)
        finally:
            server.shutdown()
            server.server_close()


class TestInferenceRepositoryAndChat(unittest.TestCase):
    def test_compatibility_and_error_translation(self) -> None:
        ok, msg = InferenceScheduler.check_compatibility(BackendType.LLAMA_CPP, ModelFormat.AWQ)
        self.assertFalse(ok)
        self.assertIn("不兼容", msg)

        tr = ErrorTranslator.translate("ggml_cuda_op_mul_mat: CUDA error: out of memory")
        self.assertIn("OOM", tr.friendly_title)
        self.assertGreaterEqual(len(tr.troubleshooting_steps), 2)

        # 验证端口占用检测
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
            srv.bind(("127.0.0.1", 0))
            srv.listen(1)
            busy_port = srv.getsockname()[1]
            self.assertTrue(InferenceScheduler.is_port_in_use("127.0.0.1", busy_port))

        class _Proc:
            def __init__(self, code):
                self.code = code

            def poll(self):
                return self.code

        sched = InferenceScheduler()
        self.assertFalse(sched.is_running())
        sched._process = _Proc(None)
        self.assertTrue(sched.is_running())
        sched._process = _Proc(1)
        self.assertFalse(sched.is_running())

    def test_empty_custom_backend_is_rejected_before_popen(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            model = Path(td) / "Qwen2.5-7B-Instruct-Q4_K_M.gguf"
            model.write_bytes(b"GGUF")
            cfg = InferenceLaunchConfig(
                backend=BackendType.CUSTOM,
                backend_executable=Path("."),
                model_path=model,
                model_format=ModelFormat.GGUF,
            )
            errors = InferenceScheduler().preflight_validate(cfg)
            self.assertTrue(errors)
            self.assertIn("自定义推理后端未配置", errors[0])

    def test_llama_device_parsing_and_card_backend_adaptation(self) -> None:
        output = "Available devices:\n  Vulkan0: NVIDIA GeForce RTX 5070 Laptop GPU\n  Vulkan1: Intel GPU\n"
        devices = parse_llama_devices(output)
        self.assertEqual(devices, ["Vulkan0", "Vulkan1"])
        self.assertEqual(preferred_llama_backend(devices), "Vulkan")
        self.assertEqual(preferred_llama_backend(["CUDA0", "Vulkan0"]), "CUDA")
        self.assertEqual(preferred_llama_backend(["CPU"]), "CPU")

        from perchlm.core.hardware import RecommendationCard

        card = RecommendationCard(
            param_range="1B-7B",
            quant_levels=["Q4_K_M"],
            backend_priority=["llama.cpp CUDA"],
            max_context=4096,
            recommended_context_range="2048-4096",
            device_mode="CUDA + 分层 offload",
            offload_layers=20,
        )
        adapted = adapt_card_to_runtime_backend(card, devices)
        self.assertEqual(adapted.backend_priority, ["llama.cpp Vulkan"])
        self.assertIn("Vulkan", adapted.device_mode)
        self.assertEqual(adapted.offload_layers, 20)

    def test_vision_capability_requires_mmproj(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            text_model = root / "Qwen2.5-7B-Instruct-Q4_K_M.gguf"
            vision_model = root / "Qwen2-VL-7B-Instruct-Q4_K_M.gguf"
            text_model.write_bytes(b"GGUF")
            vision_model.write_bytes(b"GGUF")
            self.assertFalse(looks_like_vision_model(text_model))
            self.assertFalse(vision_support_status(text_model)[0])
            self.assertTrue(looks_like_vision_model(vision_model))
            self.assertFalse(vision_support_status(vision_model)[0])
            mmproj = root / "mmproj-Qwen2-VL-7B-Instruct-f16.gguf"
            mmproj.write_bytes(b"GGUF")
            self.assertTrue(vision_support_status(vision_model)[0])
            self.assertEqual(find_mmproj_for_model(vision_model), mmproj)

            cfg = InferenceLaunchConfig(
                backend=BackendType.LLAMA_CPP,
                backend_executable=Path("llama-server.exe"),
                model_path=vision_model,
                model_format=ModelFormat.GGUF,
                mmproj_path=mmproj,
            )
            cmd = InferenceScheduler().build_command(cfg)
            self.assertIn("--mmproj", cmd)
            self.assertIn(str(mmproj), cmd)

    def test_attachment_text_reader(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "notes.txt"
            path.write_text("第一行\n第二行", encoding="utf-8")
            text, truncated = read_text_attachment(path)
            self.assertIn("第一行", text)
            self.assertFalse(truncated)

    def test_repository_scan_tags_and_offline_export(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "models"
            root.mkdir()
            mdl = root / "Qwen2.5-7B-Instruct-Q4_K_M.gguf"
            mdl.write_bytes(b"GGUF_MOCK_DATA")
            exe = Path(td) / "llama-server.exe"
            exe.write_bytes(b"MZ_MOCK_EXE")

            repo = LocalModelRepository(Path(td) / "index.json")
            s1 = repo.incremental_scan(root)
            self.assertEqual(s1["added"], 1)
            s2 = repo.incremental_scan(root)
            self.assertEqual(s2["skipped"], 1)

            rec = next(iter(repo.records.values()))
            self.assertEqual(rec.param_size, "7B")
            self.assertEqual(rec.quant_type, "Q4_K_M")
            repo.batch_add_tags([rec.file_path], ["代码", "常用"])
            self.assertEqual(len(repo.filter_models(tag="代码")), 1)

            zip_path = repo.export_offline_bundle(mdl, exe, Path(td) / "offline_pack.zip")
            with zipfile.ZipFile(zip_path) as zf:
                names = set(zf.namelist())
                self.assertIn("一键启动推理.bat", names)
                self.assertIn(mdl.name, names)
                self.assertIn(exe.name, names)

    def test_chat_export_multimodal_and_dual_arena(self) -> None:
        self.assertIn("代码助手", BUILTIN_PROMPT_TEMPLATES)
        sess = ChatSession(session_id="s1", title="架构讨论")
        sess.messages.append(ChatMessage(role="user", content="请解释 GGUF 量化"))
        sess.messages.append(ChatMessage(role="assistant", content="GGUF 是 llama.cpp 的二进制模型格式。"))
        md = sess.export_markdown()
        self.assertIn("参数快照", md)
        self.assertIn("系统提示词", md)

        sess.messages.append(ChatMessage(role="assistant", content=""))
        payload = sess.build_openai_messages()
        self.assertEqual(len(payload), 3)  # system + user + 正常 assistant，空占位被跳过

        with tempfile.TemporaryDirectory() as td:
            img = Path(td) / "demo.png"
            img.write_bytes(b"\x89PNG\r\n\x1a\n")
            encoded = encode_image_for_openai(img)
            self.assertTrue(encoded["image_url"]["url"].startswith("data:image/png;base64,"))

        async def _fake_stream(tokens):
            for tk in tokens:
                await asyncio.sleep(0.005)
                yield tk

        arena = DualModelArenaController()
        l_buf, r_buf = [], []
        left, right = asyncio.run(
            arena.run_parallel_comparison(
                _fake_stream(["你", "好", "A"]),
                _fake_stream(["你", "好", "B"]),
                l_buf.append,
                r_buf.append,
            )
        )
        self.assertEqual(left, "你好A")
        self.assertEqual(right, "你好B")


if __name__ == "__main__":
    unittest.main()
