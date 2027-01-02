from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from tools.attribution.jetson import context


class ContextTest(unittest.TestCase):
    def test_selects_a_single_engine_and_rejects_partitioned_cache(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            first = root / "graph_0_sm87.engine"
            first.touch()
            (root / "graph.profile").touch()
            self.assertEqual(context.engine(root), first)
            (root / "graph_1_sm87.engine").touch()
            with self.assertRaisesRegex(ValueError, "2"):
                context.engine(root)

    def test_records_explicit_experimental_builder_options(self):
        provider, options = context.build_provider(Path("engine"), level=3, workspace_gib=16)
        self.assertEqual(provider, "TensorrtExecutionProvider")
        self.assertEqual(options["trt_builder_optimization_level"], "3")
        self.assertEqual(options["trt_max_workspace_size"], str(16 * 1024**3))
        self.assertEqual(options["trt_fp16_enable"], "False")
        self.assertEqual(options["trt_engine_cache_enable"], "True")
        self.assertEqual(options["trt_detailed_build_log"], "True")

    def test_workspace_can_be_left_to_tensorrt(self):
        _, options = context.build_provider(Path("engine"), level=3, workspace_gib=None)
        self.assertNotIn("trt_max_workspace_size", options)
        self.assertIsNone(context.workspace_limit("0"))
        self.assertEqual(context.workspace_limit("16"), 16)
        with self.assertRaises(ValueError):
            context.workspace_limit("-1")
