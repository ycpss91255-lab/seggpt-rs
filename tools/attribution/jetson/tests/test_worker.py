import unittest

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
