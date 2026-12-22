"""国内源/镜像下载回归测试：内置校验、缓存升级、主源失败自动回退。"""

from __future__ import annotations

import asyncio
import hashlib
import http.server
import json
import socketserver
import tempfile
import threading
import time
import unittest
from dataclasses import asdict
from pathlib import Path

from perchlm.core.downloader import (
    DownloadMirror,
    DownloadStatus,
    DownloadTask,
    ModelDownloadManager,
    ModelSource,
)
from perchlm.core.market import BUILTIN_CATALOG, MarketCatalogManager


class _BadHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format, *args):  # noqa: A002
        return

    def do_HEAD(self):  # noqa: N802
        self.send_response(503)
        self.end_headers()

    def do_GET(self):  # noqa: N802
        self.send_response(503)
        self.end_headers()


class _GoodRangeHandler(http.server.BaseHTTPRequestHandler):
    payload = b""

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
        else:
            chunk = self.payload
            self.send_response(200)
        self.send_header("Content-Length", str(len(chunk)))
        self.end_headers()
        self.wfile.write(chunk)


class TestBuiltinCatalogMetadata(unittest.TestCase):
    def test_builtin_models_have_checksums_and_fallbacks(self) -> None:
        for item in BUILTIN_CATALOG:
            self.assertTrue(item.sha256 and len(item.sha256) == 64, item.model_id)
            self.assertTrue(item.fallbacks, item.model_id)
            for mirror in item.fallbacks:
                self.assertTrue(mirror.url.startswith("https://"), item.model_id)
                self.assertIsInstance(mirror.source, ModelSource)

    def test_vision_model_has_mmproj_companion(self) -> None:
        item = next(i for i in BUILTIN_CATALOG if i.model_id == "qwen2-vl-7b-q4")
        self.assertTrue(item.mmproj_url.startswith("https://"))
        self.assertTrue(item.mmproj_filename.startswith("mmproj"))
        self.assertTrue(item.mmproj_sha256 and len(item.mmproj_sha256) == 64)
        self.assertTrue(item.mmproj_fallbacks)
        self.assertGreater(item.mmproj_size_gb, 0)

    def test_old_cache_without_checksum_is_upgraded(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cache = Path(td) / "market_cache.json"
            old = asdict(BUILTIN_CATALOG[0])
            old.pop("sha256", None)
            old.pop("fallbacks", None)
            cache.write_text(
                json.dumps({"version": 2, "items": [old]}, ensure_ascii=False), encoding="utf-8"
            )
            catalog = MarketCatalogManager(cache_file=cache)
            refreshed = next(i for i in catalog.items if i.model_id == BUILTIN_CATALOG[0].model_id)
            self.assertEqual(refreshed.sha256, BUILTIN_CATALOG[0].sha256)
            self.assertTrue(refreshed.fallbacks)
            # 再次保存/加载，fallback 反序列化后仍可用
            catalog2 = MarketCatalogManager(cache_file=cache)
            refreshed2 = next(i for i in catalog2.items if i.model_id == BUILTIN_CATALOG[0].model_id)
            self.assertTrue(refreshed2.fallbacks)


class TestDownloadSourceFallback(unittest.TestCase):
    def test_faster_source_is_selected_before_download(self) -> None:
        payload = b"GGUF" + b"PerchLM-speed-test-" * 60000
        expected_sha = hashlib.sha256(payload).hexdigest()

        class FastHandler(_GoodRangeHandler):
            pass

        class SlowHandler(_GoodRangeHandler):
            def do_GET(self):  # noqa: N802
                time.sleep(0.12)
                super().do_GET()

        FastHandler.payload = payload
        SlowHandler.payload = payload
        with socketserver.TCPServer(("127.0.0.1", 0), SlowHandler) as slow, socketserver.TCPServer(
            ("127.0.0.1", 0), FastHandler
        ) as fast:
            slow_port = slow.server_address[1]
            fast_port = fast.server_address[1]
            threading.Thread(target=slow.serve_forever, daemon=True).start()
            threading.Thread(target=fast.serve_forever, daemon=True).start()
            try:
                with tempfile.TemporaryDirectory() as td:
                    mgr = ModelDownloadManager(
                        root_dir=Path(td), chunks_per_task=2, chunk_size_bytes=32 * 1024
                    )
                    task = DownloadTask(
                        task_id="speed",
                        url=f"http://127.0.0.1:{slow_port}/slow.gguf",
                        source=ModelSource.MODELSCOPE,
                        author="Test",
                        model_name="Speed",
                        quant_version="Q4_K_M",
                        filename="speed.gguf",
                        expected_sha256=expected_sha,
                        fallbacks=[
                            DownloadMirror(
                                f"http://127.0.0.1:{fast_port}/fast.gguf",
                                ModelSource.HUGGINGFACE,
                            )
                        ],
                    )
                    out_file = asyncio.run(mgr.download_task(task))
                    self.assertEqual(out_file.read_bytes(), payload)
                    self.assertEqual(task.status, DownloadStatus.COMPLETED)
                    self.assertEqual(task.source, ModelSource.HUGGINGFACE)
                    self.assertTrue(task.url.endswith("/fast.gguf"))
            finally:
                slow.shutdown()
                fast.shutdown()

    def test_primary_source_failure_falls_back_and_verifies_sha256(self) -> None:
        payload = b"PerchLM-fallback-download-data-" * 3000
        expected_sha = hashlib.sha256(payload).hexdigest()

        class GoodHandler(_GoodRangeHandler):
            pass

        GoodHandler.payload = payload
        with socketserver.TCPServer(("127.0.0.1", 0), _BadHandler) as bad, socketserver.TCPServer(
            ("127.0.0.1", 0), GoodHandler
        ) as good:
            bad_port = bad.server_address[1]
            good_port = good.server_address[1]
            threading.Thread(target=bad.serve_forever, daemon=True).start()
            threading.Thread(target=good.serve_forever, daemon=True).start()
            try:
                with tempfile.TemporaryDirectory() as td:
                    mgr = ModelDownloadManager(
                        root_dir=Path(td), chunks_per_task=2, chunk_size_bytes=16 * 1024
                    )
                    task = DownloadTask(
                        task_id="fallback",
                        url=f"http://127.0.0.1:{bad_port}/primary.gguf",
                        source=ModelSource.MODELSCOPE,
                        author="Test",
                        model_name="Fallback",
                        quant_version="Q4_K_M",
                        filename="fallback.gguf",
                        expected_sha256=expected_sha,
                        fallbacks=[
                            DownloadMirror(
                                f"http://127.0.0.1:{good_port}/fallback.gguf",
                                ModelSource.HUGGINGFACE,
                            )
                        ],
                    )
                    out_file = asyncio.run(mgr.download_task(task))
                    self.assertEqual(out_file.read_bytes(), payload)
                    self.assertEqual(task.status, DownloadStatus.COMPLETED)
                    self.assertEqual(task.source, ModelSource.HUGGINGFACE)
                    self.assertTrue(task.url.endswith("/fallback.gguf"))
            finally:
                bad.shutdown()
                good.shutdown()


if __name__ == "__main__":
    unittest.main()
