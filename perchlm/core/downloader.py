"""PerchLM 模型下载引擎（多源分片并发 + 断点续传 + SHA256 校验 + 分源代理）。

严格实现《PerchLM 开发总提示词》第 2.2 节与 4.7 节规范：
- 下载前空间预检与预计耗时估算
- HTTP Range 分块断点续传与可配置并发分片数
- 实时瞬时速度、平均速度、进度百分比、已下载大小、剩余时间
- 暂停、继续、取消（取消时彻底清理临时分片文件，不留残片）
- 下载完成自动 SHA256 校验
- 按「作者/模型名/量化版本」自动建目录
- 分源独立代理：Hugging Face 独立代理，魔搭 ModelScope 走直连
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import hashlib
import json
import re
import shutil
import threading
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Callable, Dict, List, Optional
from urllib.request import ProxyHandler, Request, build_opener


_INVALID_PATH_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def _safe_path_segment(value: str, fallback: str) -> str:
    """清理下载路径中的非法字符，避免自定义文件名/模型名造成路径越界或 Windows 非法名。"""
    text = _INVALID_PATH_CHARS.sub("_", str(value or "").strip())
    text = text.rstrip(" .")
    if not text or text in (".", ".."):
        text = fallback
    return text[:120]


class ModelSource(str, Enum):
    HUGGINGFACE = "huggingface"
    MODELSCOPE = "modelscope"
    CUSTOM = "custom"


class DownloadStatus(str, Enum):
    QUEUED = "queued"
    DOWNLOADING = "downloading"
    PAUSED = "paused"
    VERIFYING = "verifying"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    FAILED = "failed"


@dataclass
class ProxyConfig:
    global_enabled: bool = False
    global_proxy: str = ""
    per_source_proxy: Dict[ModelSource, Optional[str]] = field(
        default_factory=lambda: {
            ModelSource.HUGGINGFACE: None,  # 可单独配置代理，如 http://127.0.0.1:7890
            ModelSource.MODELSCOPE: "",     # 空串表示强制直连，不受全局代理影响
        }
    )

    def resolve_proxy(self, source: ModelSource) -> Optional[str]:
        """4.7 分源独立代理：HF 单独代理，魔搭直连，互不影响。"""
        if source in self.per_source_proxy:
            val = self.per_source_proxy[source]
            if val == "":
                return None  # 显式直连
            if val is not None:
                return val
        return self.global_proxy if (self.global_enabled and self.global_proxy) else None


@dataclass
class DownloadProgress:
    task_id: str
    downloaded_bytes: int
    total_bytes: int
    instant_speed_bps: float
    avg_speed_bps: float
    percent: float
    eta_seconds: Optional[float]
    status: DownloadStatus


@dataclass
class DownloadMirror:
    """备用下载源；与主源是同一个文件（同 SHA256）时才会被自动尝试。"""

    url: str
    source: ModelSource


@dataclass
class DownloadTask:
    task_id: str
    url: str
    source: ModelSource
    author: str
    model_name: str
    quant_version: str
    filename: str
    expected_sha256: Optional[str] = None
    total_bytes: int = 0
    downloaded_bytes: int = 0
    status: DownloadStatus = DownloadStatus.QUEUED
    error_message: str = ""
    fallbacks: List[DownloadMirror] = field(default_factory=list)

    def target_path(self, root_dir: Path) -> Path:
        filename = str(self.filename).replace("\\", "/").rsplit("/", 1)[-1]
        filename = filename.split("?", 1)[0].split("#", 1)[0]
        return (
            root_dir
            / _safe_path_segment(self.author, "unknown")
            / _safe_path_segment(self.model_name, "model")
            / _safe_path_segment(self.quant_version, "quant")
            / _safe_path_segment(filename, "model.gguf")
        )


class ModelDownloadManager:
    """支持多任务排队、并发分片与断点续传的下载调度器。"""

    def __init__(
        self,
        root_dir: Path,
        proxy_config: Optional[ProxyConfig] = None,
        max_concurrent_tasks: int = 2,
        chunks_per_task: int = 4,
        chunk_size_bytes: int = 4 * 1024 * 1024,
    ) -> None:
        self.root_dir = Path(root_dir)
        self.root_dir.mkdir(parents=True, exist_ok=True)
        self.proxy_config = proxy_config or ProxyConfig()
        self.max_concurrent_tasks = max(1, max_concurrent_tasks)
        self.chunks_per_task = max(1, chunks_per_task)
        self.chunk_size_bytes = chunk_size_bytes
        self.source_probe_bytes = 512 * 1024  # 多源测速只读 512KB 文件头
        self.tasks: Dict[str, DownloadTask] = {}
        self._pause_flags: Dict[str, bool] = {}
        self._cancel_flags: Dict[str, bool] = {}
        # 每个下载任务在独立的 QThread + asyncio 事件循环里运行，不能用跨事件循环共享的
        # asyncio.Semaphore（会报 attached to a different loop），改用线程信号量。
        self._thread_semaphore = threading.Semaphore(self.max_concurrent_tasks)

    @asynccontextmanager
    async def _task_slot(self):
        await asyncio.to_thread(self._thread_semaphore.acquire)
        try:
            yield
        finally:
            self._thread_semaphore.release()

    def preflight_check(
        self, file_size_bytes: int, assumed_bandwidth_mbps: float = 20.0
    ) -> Dict[str, object]:
        """2.2 下载前空间校验与预计耗时估算。"""
        usage = shutil.disk_usage(self.root_dir)
        size_gb = file_size_bytes / (1024 ** 3)
        free_gb = usage.free / (1024 ** 3)
        ok = file_size_bytes <= usage.free
        bytes_per_sec = max(1.0, assumed_bandwidth_mbps * 1024 * 1024 / 8.0)
        eta_sec = file_size_bytes / bytes_per_sec
        return {
            "disk_ok": ok,
            "file_size_gb": round(size_gb, 3),
            "free_space_gb": round(free_gb, 3),
            "estimated_seconds": round(eta_sec, 1),
            "message": "空间校验通过" if ok else f"磁盘剩余空间不足（需 {size_gb:.2f} GB，仅剩 {free_gb:.2f} GB）",
        }

    def pause(self, task_id: str) -> None:
        self._pause_flags[task_id] = True
        if task_id in self.tasks:
            self.tasks[task_id].status = DownloadStatus.PAUSED

    def resume(self, task_id: str) -> None:
        self._pause_flags[task_id] = False
        if task_id in self.tasks and self.tasks[task_id].status == DownloadStatus.PAUSED:
            self.tasks[task_id].status = DownloadStatus.QUEUED

    def cancel(self, task_id: str) -> None:
        self._cancel_flags[task_id] = True
        if task_id in self.tasks:
            task = self.tasks[task_id]
            task.status = DownloadStatus.CANCELLED
            self._cleanup_temp_parts(task)

    def _temp_dir(self, task: DownloadTask) -> Path:
        target = task.target_path(self.root_dir)
        return target.parent / f".{target.name}.parts"

    def _cleanup_temp_parts(self, task: DownloadTask) -> None:
        """取消下载时彻底清理临时分片文件，不留残片。"""
        tdir = self._temp_dir(task)
        if tdir.exists():
            shutil.rmtree(tdir, ignore_errors=True)

    def _check_cancelled(self, task: DownloadTask) -> bool:
        if self._cancel_flags.get(task.task_id):
            self._cleanup_temp_parts(task)
            task.status = DownloadStatus.CANCELLED
            return True
        return False

    @staticmethod
    def _prepare_temp_dir(tdir: Path, url: str, total_bytes: int, num_chunks: int) -> None:
        """校验/初始化分片目录元数据；已失效的旧残片自动清理。"""
        meta_file = tdir / ".meta.json"
        valid = False
        if tdir.exists():
            try:
                old = json.loads(meta_file.read_text(encoding="utf-8"))
                valid = (
                    old.get("url") == url
                    and int(old.get("total_bytes", -1)) == int(total_bytes)
                    and int(old.get("num_chunks", -1)) == int(num_chunks)
                )
            except Exception:
                valid = False
            if not valid:
                shutil.rmtree(tdir, ignore_errors=True)
        tdir.mkdir(parents=True, exist_ok=True)
        if not valid:
            meta_file.write_text(
                json.dumps(
                    {"url": url, "total_bytes": int(total_bytes), "num_chunks": int(num_chunks)},
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

    @staticmethod
    def _normalize_parts(tdir: Path, ranges: list) -> None:
        """把超长的历史分片截断到正确边界，避免合并出损坏文件。"""
        for i, start, end in ranges:
            part_file = tdir / f"part_{i:03d}.tmp"
            expected = end - start + 1
            try:
                size = part_file.stat().st_size
            except OSError:
                continue
            if size > expected:
                try:
                    with part_file.open("r+b") as f:
                        f.truncate(expected)
                except OSError:
                    pass

    @staticmethod
    def _parts_complete(tdir: Path, ranges: list) -> bool:
        for i, start, end in ranges:
            part_file = tdir / f"part_{i:03d}.tmp"
            try:
                if part_file.stat().st_size < end - start + 1:
                    return False
            except OSError:
                return False
        return True

    @staticmethod
    def compute_sha256(file_path: Path) -> str:
        h = hashlib.sha256()
        with file_path.open("rb") as f:
            while True:
                buf = f.read(1024 * 1024)
                if not buf:
                    break
                h.update(buf)
        return h.hexdigest()

    def _opener_for_source(self, source: ModelSource):
        proxy = self.proxy_config.resolve_proxy(source)
        return build_opener(ProxyHandler({"http": proxy, "https": proxy}) if proxy else ProxyHandler({}))

    def _probe_source_speed(self, url: str, source: ModelSource, *, timeout: float = 5.0) -> float:
        """读取源文件开头一小段，返回粗略 bytes/s；非 GGUF 或失败返回 0。"""
        opener = self._opener_for_source(source)
        req = Request(
            url,
            headers={
                "Range": f"bytes=0-{self.source_probe_bytes - 1}",
                "User-Agent": "PerchLM/2.0",
            },
        )
        started = time.monotonic()
        try:
            with opener.open(req, timeout=timeout) as resp:
                head = resp.read(self.source_probe_bytes)
        except Exception:
            return 0.0
        # 模型下载任务只接受 GGUF；避免把验证码/错误页当成“高速源”
        if not head or not head.startswith(b"GGUF"):
            return 0.0
        elapsed = max(0.001, time.monotonic() - started)
        return len(head) / elapsed

    def _rank_sources(self, attempts: List[tuple[str, ModelSource]]) -> List[tuple[str, ModelSource]]:
        """多源时并行测速，按速度从快到慢排序；无效源保持原顺序排在后面。"""
        if len(attempts) < 2:
            return attempts
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(attempts)) as pool:
            scores = list(pool.map(lambda item: self._probe_source_speed(item[0], item[1]), attempts))
        if not any(score > 0 for score in scores):
            return attempts
        indexed = list(zip(attempts, scores))
        # 稳定排序：有效的快源在前；都失败时按原顺序（scores 全 0，rank 相同）
        indexed.sort(key=lambda pair: pair[1], reverse=True)
        return [pair[0] for pair in indexed]

    async def download_task(
        self,
        task: DownloadTask,
        on_progress: Optional[Callable[[DownloadProgress], None]] = None,
    ) -> Path:
        """执行分块断点续传下载；主源失败后按 fallbacks 自动切换备用源（仍做 SHA256 校验）。"""
        self.tasks[task.task_id] = task
        self._pause_flags.setdefault(task.task_id, False)
        self._cancel_flags[task.task_id] = False

        attempts: List[tuple[str, ModelSource]] = [(task.url, task.source)]
        for mirror in task.fallbacks:
            if mirror.url and all(mirror.url != url for url, _source in attempts):
                attempts.append((mirror.url, mirror.source))
        # 多源时先各取一小段测速（国内网络下魔搭与 HF 镜像速度可能差很多）：
        # 开始下载就选更快的源；下载中若该源失败，仍按剩余顺序回退。
        attempts = self._rank_sources(attempts)

        last_error: Optional[Exception] = None
        for index, (url, source) in enumerate(attempts):
            if self._check_cancelled(task):
                raise asyncio.CancelledError("用户取消了下载任务")
            if self._pause_flags.get(task.task_id):
                task.status = DownloadStatus.PAUSED
                return task.target_path(self.root_dir)
            if index > 0:
                # 换源后从头开始；分片目录按 URL 绑定，显式清掉旧源残片
                self._cleanup_temp_parts(task)
                task.total_bytes = 0
                task.downloaded_bytes = 0
                task.error_message = ""
            task.url = url
            task.source = source
            try:
                return await self._download_task_once(task, on_progress)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                if self._pause_flags.get(task.task_id):
                    task.status = DownloadStatus.PAUSED
                    return task.target_path(self.root_dir)
                if self._cancel_flags.get(task.task_id):
                    self._cleanup_temp_parts(task)
                    task.status = DownloadStatus.CANCELLED
                    raise asyncio.CancelledError("用户取消了下载任务") from exc
                if "磁盘剩余空间不足" in str(exc):
                    break
        task.status = DownloadStatus.FAILED
        if last_error is None:
            last_error = OSError("没有可用的下载源")
        task.error_message = str(last_error)
        raise last_error

    async def _download_task_once(
        self,
        task: DownloadTask,
        on_progress: Optional[Callable[[DownloadProgress], None]] = None,
    ) -> Path:
        """使用当前 task.url/task.source 完成一次完整下载尝试。"""
        opener = self._opener_for_source(task.source)

        async with self._task_slot():
            # 1. 拉取文件大小
            if task.total_bytes <= 0:
                task.total_bytes = await asyncio.to_thread(self._fetch_content_length, opener, task.url)
            if task.total_bytes <= 0:
                task.status = DownloadStatus.FAILED
                raise OSError("无法获取模型文件大小，下载已中止")

            # 2. 空间预检
            preflight = self.preflight_check(task.total_bytes)
            if not preflight["disk_ok"]:
                task.status = DownloadStatus.FAILED
                task.error_message = str(preflight["message"])
                raise OSError(task.error_message)

            target = task.target_path(self.root_dir)
            target.parent.mkdir(parents=True, exist_ok=True)
            tdir = self._temp_dir(task)

            # 3. 切分分片区间
            num_chunks = min(self.chunks_per_task, max(1, (task.total_bytes + self.chunk_size_bytes - 1) // self.chunk_size_bytes))
            part_size = task.total_bytes // num_chunks
            ranges = []
            for i in range(num_chunks):
                start = i * part_size
                end = (task.total_bytes - 1) if i == num_chunks - 1 else (start + part_size - 1)
                ranges.append((i, start, end))

            # 分片目录与本任务绑定：地址、总大小或分片数变化时自动丢弃旧残片
            self._prepare_temp_dir(tdir, task.url, task.total_bytes, num_chunks)
            self._normalize_parts(tdir, ranges)
            task.downloaded_bytes = 0
            for i, start, end in ranges:
                pf = tdir / f"part_{i:03d}.tmp"
                try:
                    task.downloaded_bytes += min(pf.stat().st_size, end - start + 1)
                except OSError:
                    pass

            task.status = DownloadStatus.DOWNLOADING
            start_ts = time.monotonic()

            async def _worker(idx: int, start: int, end: int) -> None:
                if self._cancel_flags.get(task.task_id) or self._pause_flags.get(task.task_id):
                    return
                part_file = tdir / f"part_{idx:03d}.tmp"
                await asyncio.to_thread(
                    self._download_range, opener, task, part_file, start, end, start_ts, on_progress
                )

            # 分片可能因取消/外部清理而丢失，这里循环补齐，直到全部完成或被暂停/取消
            while True:
                if self._check_cancelled(task):
                    raise asyncio.CancelledError("用户取消了下载任务")
                if self._pause_flags.get(task.task_id):
                    task.status = DownloadStatus.PAUSED
                    return target

                self._normalize_parts(tdir, ranges)
                await asyncio.gather(*[_worker(i, s, e) for i, s, e in ranges])

                if self._check_cancelled(task):
                    raise asyncio.CancelledError("用户取消了下载任务")
                if self._pause_flags.get(task.task_id):
                    task.status = DownloadStatus.PAUSED
                    return target
                if self._parts_complete(tdir, ranges):
                    break

            # 4. 合并分片
            with target.open("wb") as out_f:
                for i, _, _ in ranges:
                    part_file = tdir / f"part_{i:03d}.tmp"
                    with part_file.open("rb") as pf:
                        shutil.copyfileobj(pf, out_f, length=1024 * 1024)
            self._cleanup_temp_parts(task)

            # 5. 自动校验 SHA256
            if task.expected_sha256:
                task.status = DownloadStatus.VERIFYING
                actual = await asyncio.to_thread(self.compute_sha256, target)
                if actual.lower() != task.expected_sha256.lower():
                    task.status = DownloadStatus.FAILED
                    task.error_message = f"SHA256 校验失败：期望 {task.expected_sha256[:12]}...，实际 {actual[:12]}..."
                    # 校验失败的损坏文件不能留在模型目录里，避免被模型库扫描成可用模型
                    try:
                        target.unlink(missing_ok=True)
                    except OSError:
                        pass
                    raise ValueError(task.error_message)

            task.status = DownloadStatus.COMPLETED
            if on_progress:
                elapsed = max(0.001, time.monotonic() - start_ts)
                on_progress(
                    DownloadProgress(
                        task_id=task.task_id,
                        downloaded_bytes=task.total_bytes,
                        total_bytes=task.total_bytes,
                        instant_speed_bps=0.0,
                        avg_speed_bps=task.total_bytes / elapsed,
                        percent=100.0,
                        eta_seconds=0.0,
                        status=DownloadStatus.COMPLETED,
                    )
                )
            return target

    @staticmethod
    def _parse_content_range_total(value: str) -> int:
        """从 Content-Range: bytes 0-0/1117320736 中解析文件总大小。"""
        if not value:
            return 0
        m = re.search(r"/(\d+)\s*$", value)
        return int(m.group(1)) if m else 0

    def _fetch_content_length(self, opener, url: str) -> int:
        """获取文件总大小。

        某些模型源（如 ModelScope 的下载直链）对 HEAD 请求返回 200 但不带
        Content-Length，此时改用 `Range: bytes=0-0` 探测 Content-Range。
        """
        try:
            req = Request(url, method="HEAD", headers={"User-Agent": "PerchLM/2.0"})
            with opener.open(req, timeout=15) as resp:
                cl = resp.headers.get("Content-Length")
                if cl and cl.isdigit() and int(cl) > 0:
                    return int(cl)
                total = self._parse_content_range_total(resp.headers.get("Content-Range") or "")
                if total > 0:
                    return total
        except Exception:
            pass

        try:
            req = Request(
                url,
                headers={"Range": "bytes=0-0", "User-Agent": "PerchLM/2.0"},
            )
            with opener.open(req, timeout=20) as resp:
                total = self._parse_content_range_total(resp.headers.get("Content-Range") or "")
                if total > 0:
                    return total
                cl = resp.headers.get("Content-Length")
                if cl and cl.isdigit() and int(cl) > 0:
                    return int(cl)
        except Exception as exc:
            raise OSError(f"无法获取模型文件大小，请检查网络后重试：{exc}") from exc
        raise OSError("无法获取模型文件大小：服务器未返回 Content-Length / Content-Range 信息")

    def _download_range(
        self,
        opener,
        task: DownloadTask,
        part_file: Path,
        start: int,
        end: int,
        start_ts: float,
        on_progress: Optional[Callable[[DownloadProgress], None]],
    ) -> None:
        last_tick = time.monotonic()
        bytes_since_tick = 0
        last_existing = -1
        failures = 0

        while True:
            if self._cancel_flags.get(task.task_id) or self._pause_flags.get(task.task_id):
                return
            expected = end - start + 1
            try:
                # 分片目录可能被取消清理或外部程序删掉：自动重建并续传
                part_file.parent.mkdir(parents=True, exist_ok=True)
                existing = part_file.stat().st_size if part_file.exists() else 0
            except OSError:
                existing = 0
            if existing > expected:
                try:
                    with part_file.open("r+b") as f:
                        f.truncate(expected)
                    existing = expected
                except OSError:
                    existing = expected
            if last_existing >= 0 and existing < last_existing:
                # 已有分片丢失，扣回进度后从该分片起点重新下载
                task.downloaded_bytes = max(0, task.downloaded_bytes - (last_existing - existing))
            last_existing = existing

            cur_start = start + existing
            if cur_start > end:
                return

            try:
                before = existing
                req = Request(task.url, headers={"Range": f"bytes={cur_start}-{end}"})
                with opener.open(req, timeout=30) as resp, part_file.open("ab") as f:
                    while True:
                        if self._cancel_flags.get(task.task_id) or self._pause_flags.get(task.task_id):
                            return
                        buf = resp.read(64 * 1024)
                        if not buf:
                            break
                        f.write(buf)
                        n = len(buf)
                        task.downloaded_bytes += n
                        bytes_since_tick += n
                        now = time.monotonic()
                        dt = now - last_tick
                        if on_progress and dt >= 0.25:
                            elapsed = max(0.001, now - start_ts)
                            inst_spd = bytes_since_tick / dt
                            avg_spd = task.downloaded_bytes / elapsed
                            rem = max(0, task.total_bytes - task.downloaded_bytes)
                            eta = rem / avg_spd if avg_spd > 0 else None
                            pct = (task.downloaded_bytes / task.total_bytes * 100.0) if task.total_bytes > 0 else 0.0
                            on_progress(
                                DownloadProgress(
                                    task_id=task.task_id,
                                    downloaded_bytes=task.downloaded_bytes,
                                    total_bytes=task.total_bytes,
                                    instant_speed_bps=inst_spd,
                                    avg_speed_bps=avg_spd,
                                    percent=min(100.0, round(pct, 2)),
                                    eta_seconds=round(eta, 1) if eta is not None else None,
                                    status=DownloadStatus.DOWNLOADING,
                                )
                            )
                            last_tick = now
                            bytes_since_tick = 0
                try:
                    after = part_file.stat().st_size if part_file.exists() else 0
                except OSError:
                    after = 0
                if after > before:
                    failures = 0
                    continue
                # 没读到任何新数据：按瞬时错误重试，超过次数才真正失败
                failures += 1
                if failures > 5:
                    raise OSError("下载服务器返回空数据，自动重试 5 次仍失败")
                time.sleep(min(2.0, 0.3 * failures))
            except Exception:
                if self._cancel_flags.get(task.task_id) or self._pause_flags.get(task.task_id):
                    return
                failures += 1
                if failures > 5:
                    raise
                time.sleep(min(2.0, 0.3 * failures))
