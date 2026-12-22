"""v4.1.1 硬件推荐：区间估算矩阵、双模型合并、共享内存、实测回写、空闲只提示。"""

from __future__ import annotations

import json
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
    HardwareRecommendationEngine,
    dual_model_fit,
    evaluate_model_fit,
    parse_llama_memory_log,
    recommended_param_range,
    vram_status_hint,
)
from perchlm.core.market import BUILTIN_CATALOG


MODELS = {"1.5B": (1.5, 1.12), "3B": (3.0, 2.10), "7B": (7.0, 4.68), "14B": (14.0, 8.99)}
EXPECTED = {
    4096: {
        0: ["amber", "amber", "amber", "amber"],
        4: ["green", "green", "amber", "amber"],
        6: ["green", "green", "critical", "amber"],
        8: ["green", "green", "green", "amber"],
        12: ["green", "green", "green", "critical"],
        16: ["green", "green", "green", "green"],
    },
    16384: {
        0: ["amber", "amber", "amber", "amber"],
        4: ["green", "critical", "amber", "amber"],
        6: ["green", "green", "amber", "amber"],
        8: ["green", "green", "green", "amber"],
        12: ["green", "green", "green", "critical"],
        16: ["green", "green", "green", "green"],
    },
}


def _profile(total_vram: float, *, free_vram: float | None = None, total_ram: float = 16.0, free_ram: float | None = None) -> HardwareProfile:
    return HardwareProfile(
        os_name="Windows", os_version="11", cpu_model="test", cpu_physical_cores=8,
        cpu_logical_threads=16, total_ram_gb=total_ram,
        free_ram_gb=total_ram if free_ram is None else free_ram,
        gpus=[GpuInfo(0, "Test GPU", GpuVendor.NVIDIA, True, total_vram,
                      total_vram if free_vram is None else free_vram, driver_version="560.94", cuda_available=True)],
        disks=[DiskInfo("C:\\", 500.0, 1000.0, DiskType.NVME)],
    )


class TestHardwareFit(unittest.TestCase):
    def test_matrix_4096_and_16384(self) -> None:
        for context, rows in EXPECTED.items():
            for vram, expected in rows.items():
                got = []
                for name, (param, weight) in MODELS.items():
                    fit = evaluate_model_fit(
                        total_vram_gb=vram, total_ram_gb=16.0, weight_gb=weight,
                        param_billions=param, context_tokens=context,
                    )
                    got.append(fit["level"])
                    self.assertLessEqual(fit["estimated_low_gb"], fit["estimated_gb"])
                    self.assertLessEqual(fit["estimated_gb"], fit["estimated_high_gb"])
                    if vram == 0:
                        self.assertIn("使用共享内存", fit["label"])
                        self.assertNotIn("显存", fit["label"])
                    if fit["level"] == "green":
                        self.assertTrue(fit["label"].startswith("推荐 · 流畅运行"))
                        self.assertEqual(fit["color"], "#3FB950")
                    elif fit["level"] == "critical":
                        self.assertTrue(fit["label"].startswith("可以运行，上下文开大时速度会变慢"))
                        self.assertEqual(fit["color"], "#93C5FD")
                    elif fit["level"] == "amber":
                        self.assertTrue(fit["label"].startswith("可以运行，速度较慢"))
                    else:
                        self.assertTrue(fit["label"].startswith("不推荐，内存可能不足"))
                self.assertEqual(got, expected, f"ctx={context} vram={vram} got={got}")

    def test_8gb_7b_4096_green_and_16384_not_green(self) -> None:
        a = evaluate_model_fit(total_vram_gb=8, total_ram_gb=16, weight_gb=4.68, param_billions=7.0, context_tokens=4096)
        b = evaluate_model_fit(total_vram_gb=8, total_ram_gb=16, weight_gb=4.68, param_billions=7.0, context_tokens=32768)
        self.assertEqual((a["level"], a["label"]), ("green", "推荐 · 流畅运行"))
        self.assertIn(b["level"], ("critical", "amber"))
        self.assertNotIn("流畅", b["label"])

    def test_moe_uncertain_interval_and_suffix(self) -> None:
        fit = evaluate_model_fit(total_vram_gb=8, total_ram_gb=16, weight_gb=4.68, param_billions=7.0, context_tokens=4096, architecture="MoE")
        self.assertTrue(fit["architecture_uncertain"])
        self.assertEqual(fit["interval_ratio"], 0.15)
        self.assertIn("估算", fit["label"])

    def test_dual_models_combined_8gb_7b_plus_1p5b(self) -> None:
        profile = _profile(8.0, free_vram=1.0)
        fit = dual_model_fit(profile, [(4.68, 7.0), (1.12, 1.5)], context_tokens=4096)
        self.assertNotEqual(fit["level"], "green")
        self.assertIn("双模型合计", fit["label"])
        self.assertGreater(fit["estimated_gb"], 7.0)

    def test_local_8gb_qwen7b_card_green_free_only_hint(self) -> None:
        profile = _profile(8.0, free_vram=1.0)
        qwen7 = next(m for m in BUILTIN_CATALOG if m.model_id == "qwen2.5-7b-q4")
        label, color = qwen7.hardware_fit_status(profile)
        self.assertTrue(label.startswith("推荐"))
        self.assertEqual(color, "#3FB950")
        self.assertEqual(recommended_param_range(profile), "1B-7B")
        self.assertEqual(HardwareRecommendationEngine().recommend(profile).param_range, "1B-7B")
        self.assertIn("占用较多", vram_status_hint(profile))
        self.assertIn("当前显存剩余", vram_status_hint(_profile(8.0, free_vram=7.0)))
        self.assertEqual(
            evaluate_model_fit(total_vram_gb=8, total_ram_gb=16, weight_gb=4.68, param_billions=7.0, context_tokens=4096)["level"],
            "green",
        )

    def test_measurement_log_parse_and_priority_invalidation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            model = root / "Qwen2.5-7B-Instruct-Q4_K_M.gguf"
            model.write_bytes(b"x" * 100)
            log = root / "llama.log"
            mem = {"devices": [
                {"kind": "device", "model": 3100925952, "context": 159383552, "compute": 202588160},
                {"kind": "host", "model": 1576194048, "context": 75497472, "compute": 40978528},
            ]}
            log.write_text('srv notify ... "event":"status_change" data {"memory":' + json.dumps(mem) + '} "status":"loaded"', encoding="utf-8")
            parsed = parse_llama_memory_log(log)
            self.assertIsNotNone(parsed)
            total = (3100925952 + 159383552 + 202588160 + 1576194048 + 75497472 + 40978528) / (1024 ** 3)
            self.assertAlmostEqual(parsed["measured_total_gb"], round(total, 3))
            store = FitMeasurementStore(root / "measurements.json")
            profile = _profile(8.0, free_vram=1.0)
            rec = store.record(model_path=str(model), context_tokens=4096, backend="llama.cpp", profile=profile,
                               measured_total_gb=parsed["measured_total_gb"], measured_vram_gb=parsed["measured_vram_gb"], tokens_per_second=31.5)
            self.assertEqual(rec["tokens_per_second"], 31.5)
            self.assertIsNotNone(store.lookup(filename=model.name, context_tokens=4096, backend="llama.cpp", profile=profile, model_path=str(model)))
            self.assertIsNone(store.lookup(filename=model.name, context_tokens=8192, backend="llama.cpp", profile=profile, model_path=str(model)))
            # 显卡/驱动大版本变化 → 实测失效
            changed = _profile(8.0, free_vram=1.0)
            if changed.get_primary_gpu():
                changed.get_primary_gpu().driver_version = "550.00"
            self.assertIsNone(store.lookup(filename=model.name, context_tokens=4096, backend="llama.cpp", profile=changed, model_path=str(model)))
            # 模型文件变化 → 实测失效
            model.write_bytes(b"y" * 110)
            self.assertIsNone(store.lookup(filename=model.name, context_tokens=4096, backend="llama.cpp", profile=profile, model_path=str(model)))
            fit = evaluate_model_fit(total_vram_gb=8, total_ram_gb=16, weight_gb=4.68, param_billions=7.0,
                                     context_tokens=4096, measured=rec)
            self.assertTrue(fit["measured"])
            self.assertTrue(fit["label"].startswith("推荐 · 流畅运行"))
            self.assertIn("已实测", fit["label"])
            self.assertEqual(fit["measured_total_gb"], round(parsed["measured_total_gb"], 2))
            self.assertEqual(fit["tokens_per_second"], 31.5)


if __name__ == "__main__":
    unittest.main()
