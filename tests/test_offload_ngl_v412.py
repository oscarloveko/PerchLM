"""v4.1.2：-ngl 推荐（全量优先/按比例/手动尊重）、OOM 阶梯降层、双模型预算、实测签名。-ngl 层数。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from perchlm.core.hardware import (
    DiskInfo,
    DiskType,
    FitMeasurementStore,
    GpuInfo,
    GpuVendor,
    HardwareProfile,
    compute_offload_plan,
    dual_offload_plan,
    evaluate_model_fit,
    model_layer_count,
    offload_ladder,
)


def _profile(total_vram: float, *, total_ram: float = 16.0, dedicated: bool = True) -> HardwareProfile:
    return HardwareProfile(
        os_name="Windows", os_version="11", cpu_model="test", cpu_physical_cores=8,
        cpu_logical_threads=16, total_ram_gb=total_ram, free_ram_gb=total_ram,
        gpus=[GpuInfo(0, "Test GPU", GpuVendor.NVIDIA, dedicated, total_vram, total_vram,
                      driver_version="560.94", cuda_available=dedicated)],
        disks=[DiskInfo("C:\\", 500.0, 1000.0, DiskType.NVME)],
    )


SEVEN_B = {"weight_gb": 4.68, "param_billions": 7.0, "context_tokens": 4096, "total_layers": 28}


class TestOffloadPlan(unittest.TestCase):
    def test_8gb_7b_full_offload_28_layers(self) -> None:
        plan = compute_offload_plan(_profile(7.96), **SEVEN_B)
        self.assertEqual(plan["mode"], "full")
        self.assertEqual(plan["ngl"], 28)
        self.assertEqual(plan["total_layers"], 28)
        self.assertTrue(plan["full"])
        self.assertIn("全部交给显卡", plan["reason"])

    def test_free_vram_does_not_change_ngl(self) -> None:
        busy = _profile(7.96)
        busy.get_primary_gpu().free_vram_gb = 0.5
        plan = compute_offload_plan(busy, **SEVEN_B)
        self.assertEqual(plan["ngl"], 28, "空闲显存不应影响 -ngl")

    def test_4gb_7b_partial_ratio(self) -> None:
        plan = compute_offload_plan(_profile(4.0), **SEVEN_B)
        self.assertEqual(plan["mode"], "partial")
        self.assertGreater(plan["ngl"], 0)
        self.assertLess(plan["ngl"], 28)

    def test_no_gpu_uses_cpu_zero_layers(self) -> None:
        plan = compute_offload_plan(_profile(0.0, dedicated=False), **SEVEN_B)
        self.assertEqual(plan["ngl"], 0)
        self.assertEqual(plan["mode"], "cpu")

    def test_manual_value_respected(self) -> None:
        plan = compute_offload_plan(_profile(7.96), manual_ngl=17, **SEVEN_B)
        self.assertEqual(plan["ngl"], 17)
        self.assertEqual(plan["mode"], "manual")
        self.assertIn("手动", plan["reason"])

    def test_ladder_steps(self) -> None:
        self.assertEqual(offload_ladder(28), [28, 21, 14, 0])
        self.assertEqual(offload_ladder(0), [0])
        self.assertEqual(offload_ladder(2), [2, 1, 0])

    def test_layer_count_reads_gguf_block_count(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            import struct

            path = Path(td) / "Qwen2.5-7B-Instruct-Q4_K_M.gguf"
            buf = bytearray(b"GGUF")
            buf += struct.pack("<I", 3)
            buf += struct.pack("<Q", 0)
            buf += struct.pack("<Q", 2)

            def add(key: str, value: int) -> None:
                raw = key.encode("utf-8")
                buf.extend(struct.pack("<Q", len(raw)) + raw)
                buf.extend(struct.pack("<I", 4))
                buf.extend(struct.pack("<I", value))

            arch = b"qwen2"
            buf.extend(struct.pack("<Q", len("general.architecture".encode())) + "general.architecture".encode())
            buf.extend(struct.pack("<I", 8))
            buf.extend(struct.pack("<Q", len(arch)) + arch)
            add("qwen2.block_count", 28)
            path.write_bytes(bytes(buf))
            layers, estimated = model_layer_count(path, param_billions=7.0)
            self.assertEqual(layers, 28)
            self.assertFalse(estimated)
            # 不是 GGUF 时退回按参数量估算
            broken = Path(td) / "broken.gguf"
            broken.write_bytes(b"nope")
            layers2, estimated2 = model_layer_count(broken, param_billions=7.0)
            self.assertEqual(layers2, 32)
            self.assertTrue(estimated2)

    def test_dual_budget_main_full_sub_cpu(self) -> None:
        plan = dual_offload_plan(
            _profile(7.96),
            dict(SEVEN_B),
            {"weight_gb": 1.12, "param_billions": 1.5, "context_tokens": 2048, "total_layers": 28},
        )
        self.assertEqual(plan["main"]["ngl"], 28)
        self.assertEqual(plan["sub"]["ngl"], 0)
        self.assertIn("CPU", plan["strategy"])

    def test_dual_budget_both_fit_when_room(self) -> None:
        plan = dual_offload_plan(
            _profile(24.0, total_ram=64.0),
            dict(SEVEN_B),
            {"weight_gb": 1.12, "param_billions": 1.5, "context_tokens": 2048, "total_layers": 28},
        )
        self.assertEqual(plan["main"]["ngl"], 28)
        self.assertEqual(plan["sub"]["ngl"], 28)

    def test_shared_memory_never_green_without_measured_speed(self) -> None:
        fit = evaluate_model_fit(total_vram_gb=0.0, total_ram_gb=16, weight_gb=4.68, param_billions=7.0, context_tokens=4096)
        self.assertEqual(fit["level"], "amber")
        self.assertEqual(fit["label"], "可以运行，速度较慢（使用共享内存）")
        fast = evaluate_model_fit(
            total_vram_gb=0.0, total_ram_gb=16, weight_gb=4.68, param_billions=7.0, context_tokens=4096,
            measured={"measured_total_gb": 5.0, "tokens_per_second": 12.0},
        )
        self.assertEqual(fast["level"], "green")
        slow = evaluate_model_fit(
            total_vram_gb=0.0, total_ram_gb=16, weight_gb=4.68, param_billions=7.0, context_tokens=4096,
            measured={"measured_total_gb": 5.0, "tokens_per_second": 3.0},
        )
        self.assertEqual(slow["level"], "amber")

    def test_measurement_signature_includes_ngl(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            model = root / "Qwen2.5-7B-Instruct-Q4_K_M.gguf"
            model.write_bytes(b"x" * 64)
            store = FitMeasurementStore(root / "m.json")
            profile = _profile(7.96)
            store.record(model_path=str(model), context_tokens=4096, backend="llama.cpp", profile=profile,
                         measured_total_gb=4.801, tokens_per_second=1.72, offload_layers=21, offload_backend="Vulkan")
            self.assertIsNone(
                store.lookup(filename=model.name, context_tokens=4096, backend="llama.cpp",
                             profile=profile, model_path=str(model), offload_layers=28, offload_backend="Vulkan"),
                "部分卸载实测不得冒充全量结论",
            )
            self.assertIsNotNone(
                store.lookup(filename=model.name, context_tokens=4096, backend="llama.cpp",
                             profile=profile, model_path=str(model), offload_layers=21, offload_backend="Vulkan"),
            )
            self.assertIsNone(
                store.lookup(filename=model.name, context_tokens=4096, backend="llama.cpp",
                             profile=profile, model_path=str(model), offload_layers=21, offload_backend="CPU"),
            )


if __name__ == "__main__":
    unittest.main()
