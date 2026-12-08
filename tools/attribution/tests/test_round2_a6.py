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
