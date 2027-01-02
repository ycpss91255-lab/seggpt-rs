import unittest
from pathlib import Path
from tools.attribution import round2_a6


class AuditTest(unittest.TestCase):
    def test_orders_cache_seed_before_reuse_with_distinct_processes(self):
        self.assertEqual(round2_a6.plan(), [
            (language, phase)
            for phase in ("context", "cache-seed", "cache-reuse")
            for language in ("python", "rust")
        ])

    def test_only_explicit_cache_messages_are_hit_evidence(self):
        self.assertEqual(round2_a6.evidence("trt_engine_cache_enable: 1")["cache_load"], [])
        self.assertEqual(round2_a6.evidence(
            "Session Options { enable_cpu_mem_arena:1 }\n"
            "TensorRT engine deserialized from disk\n"
            "TensorrtExecutionProvider is initialized"
        ), {"options": ["Session Options { enable_cpu_mem_arena:1 }"],
            "cache_load": ["TensorRT engine deserialized from disk"], "engine_build": []})

    def test_rust_cache_reuse_points_at_same_cache_mount(self):
        args = round2_a6.command("rust", "cache-reuse", Path("data"), Path("models"),
                                  Path("contexts"), Path("out"), Path("cli"), Path("cache"))
        self.assertIn("cache:/audit-cache", args)
        self.assertEqual(args[args.index("--ep") + 1], "tensorrt")
        self.assertEqual(args[args.index("--engine-cache") + 1], "/audit-cache")

    def test_reject_failed_load_and_separate_rebuild(self):
        for line in ("Failed to load engine from cache", "Engine deserialized from disk failed",
                     "loading engine from file", "engine cache enabled"):
            self.assertFalse(round2_a6.evidence(line)["cache_load"])
        self.assertTrue(hasattr(round2_a6, "cache_status"))
        decide = round2_a6.cache_status
        self.assertEqual(decide("cache-seed", [], [], True), "seed")
        self.assertEqual(decide("context", [], [], False), "unverified")
        self.assertEqual(decide("context", [], [], True), "context-read")
        self.assertEqual(decide("cache-reuse", [], ["building engine"], True), "rebuilt")
        self.assertEqual(decide("cache-reuse", ["loaded"], [], False), "loaded")

    def test_only_reports_observed_settings(self):
        self.assertTrue(hasattr(round2_a6, "settings"))
        result = round2_a6.settings(["Session Options { enable_cpu_mem_arena:1 graph_optimization_level:3 "
                                     "intra_op_param:OrtThreadPoolParams { thread_pool_size: 4 } "
                                     "inter_op_param:OrtThreadPoolParams { thread_pool_size: 0 } }"])
        self.assertEqual(result, {"cpu_arena": 1, "graph_optimization": 3, "intra": 4, "inter": 0})
        self.assertIsNone(round2_a6.settings([])["intra"])

    def test_engine_read_requires_actual_access(self):
        from types import SimpleNamespace
        from unittest.mock import Mock

        path = Mock()
        path.name = "model.engine"
        start = SimpleNamespace(st_ino=1, st_mtime_ns=2, st_atime_ns=3)
        end = SimpleNamespace(st_ino=1, st_mtime_ns=2, st_atime_ns=4)
        path.stat.side_effect = [start, start, start, end]
        with round2_a6.engine_reads([path]) as observed:
            pass
        self.assertFalse(observed)
        with round2_a6.engine_reads([path]) as observed:
            pass
        self.assertEqual(observed, {"model.engine": [3, 4]})
