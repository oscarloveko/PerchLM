"""第七轮：启动时清理被强制退出后遗留的 llama-server 孤儿进程（只清本机 api_key 的孤儿）。"""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

import psutil

from perchlm.core.inference import cleanup_orphan_llama_servers


class _FakeProc:
    def __init__(self, pid, name, cmdline, ppid):
        self.info = {"pid": pid, "name": name, "cmdline": cmdline, "ppid": ppid}
        self.pid = pid
        self.terminated = False
        self.killed = False

    def terminate(self):
        self.terminated = True

    def kill(self):
        self.killed = True


class TestOrphanCleanup(unittest.TestCase):
    def test_kills_only_orphans_with_our_api_key(self):
        orphan = _FakeProc(101, "llama-server.exe", ["llama-server.exe", "--api-key", "KEY"], 999)
        live = _FakeProc(102, "llama-server.exe", ["llama-server.exe", "--api-key", "KEY"], 888)
        other_key = _FakeProc(103, "llama-server.exe", ["llama-server.exe", "--api-key", "OTHER"], 999)
        not_llama = _FakeProc(104, "python.exe", ["python", "--api-key", "KEY"], 999)
        procs = [orphan, live, other_key, not_llama]

        def _process(pid):
            if pid == 888:
                return SimpleNamespace(name=lambda: "PerchLM.exe")
            raise psutil.NoSuchProcess(pid)

        with mock.patch("psutil.process_iter", return_value=iter(procs)), \
                mock.patch("psutil.Process", side_effect=_process), \
                mock.patch("psutil.wait_procs", return_value=([orphan], [])):
            killed = cleanup_orphan_llama_servers("KEY")

        self.assertEqual(killed, [101])
        self.assertTrue(orphan.terminated)
        self.assertFalse(live.terminated)      # 父进程是活着的 PerchLM → 不能动
        self.assertFalse(other_key.terminated)  # 不是本机 api_key
        self.assertFalse(not_llama.terminated)  # 不是 llama-server

    def test_empty_key_does_nothing(self):
        with mock.patch("psutil.process_iter") as it:
            self.assertEqual(cleanup_orphan_llama_servers(""), [])
        it.assert_not_called()

    def test_force_kill_if_terminate_did_not_work(self):
        orphan = _FakeProc(201, "llama-server.exe", ["llama-server.exe", "--api-key", "KEY"], 999)
        with mock.patch("psutil.process_iter", return_value=iter([orphan])), \
                mock.patch("psutil.Process", side_effect=psutil.NoSuchProcess(999)), \
                mock.patch("psutil.wait_procs", return_value=([], [orphan])):
            killed = cleanup_orphan_llama_servers("KEY")
        self.assertEqual(killed, [201])
        self.assertTrue(orphan.terminated)
        self.assertTrue(orphan.killed)

    def test_main_window_calls_cleanup_before_hardware_detection(self):
        from pathlib import Path

        root = Path(__file__).resolve().parents[1]
        text = (root / "perchlm" / "ui" / "main_window.py").read_text(encoding="utf-8")
        self.assertIn("cleanup_orphan_llama_servers(self.config.api_key)", text)
        self.assertLess(
            text.index("cleanup_orphan_llama_servers(self.config.api_key)"),
            text.index("self.detector = HardwareDetector()"),
        )


if __name__ == "__main__":
    unittest.main()
