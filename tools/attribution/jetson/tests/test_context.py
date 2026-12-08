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
