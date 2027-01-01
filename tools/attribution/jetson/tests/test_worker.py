import unittest

from unittest.mock import patch

from tools.attribution.jetson import worker


class WorkerTest(unittest.TestCase):
    def test_cuda_options_follow_rust_for_large_graphs(self):
        self.assertEqual(worker.providers("cuda", 8), [
            ("CUDAExecutionProvider", {
                "use_tf32": "0", "arena_extend_strategy": "kSameAsRequested",
                "cudnn_conv_algo_search": "HEURISTIC", "cudnn_conv_use_max_workspace": "0",
                "gpu_mem_limit": str(15 * 1024**3),
            }),
        ])
        self.assertEqual(worker.providers("tensorrt", 1)[0], (
            "TensorrtExecutionProvider", {"trt_fp16_enable": "False"},
        ))

    def test_n8_arena_uses_the_same_variable_as_the_rust_worker(self):
        with patch.dict("os.environ", {"SEGGPT_N8_ARENA_BYTES": str(24 * 1024**3)}):
            self.assertEqual(worker.providers("cuda", 8)[0][1]["gpu_mem_limit"], str(24 * 1024**3))
            self.assertNotIn("gpu_mem_limit", worker.providers("cuda", 4)[0][1])
        # 舊名稱只有 Python 讀過，兩端會不一致，因此直接拒絕。
        with patch.dict("os.environ", {"I35_N8_ARENA_BYTES": "1"}), self.assertRaises(ValueError):
            worker.providers("cuda", 8)

    def test_cpu_state_reads_current_core_and_its_frequency(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            stat = root / "stat"
            fields = ["S"] + ["0"] * 35 + ["7"] + ["0"] * 10
            stat.write_text("123 (python3 (x)) " + " ".join(fields) + "\n")
            freq = root / "cpu7/cpufreq/scaling_cur_freq"
            freq.parent.mkdir(parents=True)
            freq.write_text("1344000\n")
            emc = root / "emc"
            emc.write_text("3199000000\n")
            self.assertEqual(worker.cpu_state(stat, root, emc), {"cpu": 7, "cpu_khz": 1344000, "emc_hz": 3199000000})
            freq.unlink()
            self.assertEqual(worker.cpu_state(stat, root, emc), {"cpu": 7, "cpu_khz": None, "emc_hz": 3199000000})

    def test_controls_are_explicit_and_validated(self):
        default = {"cv2_threads": None, "iobinding": False, "preprocess": "baseline", "postprocess": "baseline"}
        with patch.dict("os.environ", {}, clear=True):
            self.assertEqual(worker.controls(), default)
        with patch.dict("os.environ", {"I35_CV2_THREADS": "1", "I35_IOBINDING": "1", "I35_PY_PREPROCESS": "preallocated",
                                       "I35_PY_POSTPROCESS": "cached"}, clear=True):
            self.assertEqual(worker.controls(), {"cv2_threads": 1, "iobinding": True,
                                                 "preprocess": "preallocated", "postprocess": "cached"})
        for env in ({"I35_CV2_THREADS": "0"}, {"I35_IOBINDING": "yes"}, {"I35_PY_PREPROCESS": "fast"},
                    {"I35_PY_POSTPROCESS": "fast"}):
            with patch.dict("os.environ", env, clear=True), self.assertRaises(ValueError):
                worker.controls()

    def test_warm_measurements_exclude_first_five(self):
        calls = iter(range(200))
        rows = []
        worker.measure("warm", lambda: next(calls), rows.append)
        self.assertEqual(rows, list(range(5, 105)))

    def test_cold_measures_first_call(self):
        calls = iter(range(10))
        rows = []
        worker.measure("cold", lambda: next(calls), rows.append)
        self.assertEqual(rows, [0])


class PostprocessVariantTest(unittest.TestCase):
    def test_cached_postprocess_is_bitwise_identical(self):
        import os
        import tempfile
        from pathlib import Path

        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        (Path(workspace.name) / "data/testset").mkdir(parents=True)
        try:
            import numpy as np
            with patch.dict(os.environ, {"SEGGPT_WORKSPACE": workspace.name}):
                from tools.onnx_export import common
        except ImportError:
            self.skipTest("需要 numpy 與 cv2（CI 與量測容器內執行）")
        rng = np.random.default_rng(0)
        post = worker.cached_postprocess(common)
        for shape in ((480, 854, 3), (480, 854, 3), (720, 1280, 3)):
            pred = rng.normal(0, 1.2, (1, 3, 448, 448)).astype(np.float32)
            self.assertTrue(np.array_equal(post(pred, shape), common.postprocess(pred, shape)))


class PrewarmTest(unittest.TestCase):
    def test_prewarm_control(self):
        with patch.dict("os.environ", {"I35_CPU_PREWARM_MS": "50"}):
            self.assertEqual(worker.controls().get("cpu_prewarm_ms"), 50)
        for invalid in ("-1", "+1", " ", "", "1.5", "4294967296"):
            with patch.dict("os.environ", {"I35_CPU_PREWARM_MS": invalid}), self.assertRaises(ValueError):
                worker.controls()

    def test_prewarm_before_timing(self):
        self.assertTrue(hasattr(worker, "prewarm"))
        with patch.object(worker, "cpu_state", return_value={"cpu": 4, "cpu_khz": 100}) as state, \
                patch.object(worker, "perf_counter", side_effect=[1, 1.04, 1.06]) as clock:
            self.assertEqual(worker.prewarm(50), {"cpu": 4, "cpu_khz": 100})
            state.assert_called_once()
            self.assertEqual(clock.call_count, 3)
        source = worker.Path(worker.__file__).read_text().split("def infer():")[-1]
        self.assertLess(source.index("prewarm("), source.index("times = [perf_counter()]"))
