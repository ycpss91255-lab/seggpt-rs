import unittest

from tools.trt_compare import protocol


class PlanTest(unittest.TestCase):
    def test_build_rounds_alternate_which_version_goes_first(self):
        self.assertEqual(protocol.rounds("build", [1, 8], 3), [
            [("build", 1, 1, "trt10"), ("build", 1, 1, "trt11")],
            [("build", 8, 1, "trt10"), ("build", 8, 1, "trt11")],
            [("build", 1, 2, "trt11"), ("build", 1, 2, "trt10")],
            [("build", 8, 2, "trt11"), ("build", 8, 2, "trt10")],
            [("build", 1, 3, "trt10"), ("build", 1, 3, "trt11")],
            [("build", 8, 3, "trt10"), ("build", 8, 3, "trt11")],
        ])

    def test_two_sustained_rounds_form_abba(self):
        order = [step[3] for group in protocol.rounds("sustain", [1], 2) for step in group]
        self.assertEqual(order, ["trt10", "trt11", "trt11", "trt10"])


class ArgumentsTest(unittest.TestCase):
    def test_build_uses_fp32_and_strong_typing_on_both_versions(self):
        old = protocol.arguments(("build", 8, 1, "trt10"))
        new = protocol.arguments(("build", 8, 1, "trt11"))
        common = {"--onnx=/onnx/seggpt_n8.onnx", "--noTF32", "--builderOptimizationLevel=3",
                  "--skipInference", "--saveEngine=/engine/trt10-n8.plan"}
        self.assertLessEqual(common, set(old))
        self.assertIn("--stronglyTyped", old)
        self.assertIn("--noTF32", new)
        self.assertNotIn("--stronglyTyped", new)
        self.assertIn("--saveEngine=/engine/trt11-n8.plan", new)
        self.assertFalse([arg for arg in old + new if arg.startswith("--timingCacheFile")])

    def test_inference_aligns_spin_wait_transfers_and_graph(self):
        old = protocol.arguments(("latency", 2, 1, "trt10"))
        new = protocol.arguments(("latency", 2, 1, "trt11"))
        self.assertIn("--useSpinWait", old)
        self.assertNotIn("--useCudaGraph", old)
        self.assertIn("--noCudaGraph", new)
        self.assertIn("--includeDataTransfers", new)
        for args in (old, new):
            self.assertIn("--iterations=100", args)
            self.assertIn("--duration=0", args)
            self.assertIn("--exportTimes=/cell/times.json", args)

    def test_sustained_run_lasts_600_seconds(self):
        args = protocol.arguments(("sustain", 1, 1, "trt10"))
        self.assertIn("--duration=600", args)
        self.assertIn("--loadEngine=/engine/trt10-n1.plan", args)

    def test_diagnostic_build_is_verbose_and_does_not_replace_the_engine(self):
        args = protocol.arguments(("diagnose", 8, 1, "trt10"))
        self.assertIn("--verbose", args)
        self.assertFalse([arg for arg in args if arg.startswith("--saveEngine")])

    def test_limited_build_uses_the_seggpt_rs_workspace_cap(self):
        for version in ("trt10", "trt11"):
            args = protocol.arguments(("limited", 8, 1, version))
            self.assertIn("--memPoolSize=workspace:2048", args)
            self.assertIn("--verbose", args)
            self.assertFalse([arg for arg in args if arg.startswith("--saveEngine")])
        self.assertFalse([arg for arg in protocol.arguments(("build", 8, 1, "trt10"))
                          if arg.startswith("--memPoolSize")])

    def test_tf32_control_uses_its_own_engine_and_leaves_tf32_enabled(self):
        for version in ("trt10", "trt11"):
            build = protocol.arguments(("tf32build", 1, 1, version))
            self.assertNotIn("--noTF32", build)
            self.assertIn(f"--saveEngine=/engine/{version}-tf32-n1.plan", build)
            self.assertIn(f"--loadEngine=/engine/{version}-tf32-n1.plan",
                          protocol.arguments(("tf32latency", 1, 1, version)))


if __name__ == "__main__":
    unittest.main()
