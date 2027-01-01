from pathlib import Path
import unittest
from unittest.mock import patch

from tools.attribution.dgx import png


class PngTest(unittest.TestCase):
    def test_first_decode_and_thirty_repeats(self):
        self.assertTrue(hasattr(png, "measure"))
        calls = []
        times = png.measure(lambda: calls.append(1), iter(range(62)).__next__)
        self.assertEqual(times, [1000] * 31)
        self.assertEqual(len(calls), 31)

    def test_ten_pairs_alternate_on_the_same_png(self):
        self.assertTrue(hasattr(png, "benchmark"))
        with patch.object(png.subprocess, "check_output", return_value=str([1] * 31)) as run:
            rows = png.benchmark(Path("file.png"), Path("rust"), "1,2")
        self.assertEqual([r["language"] for r in rows], ["python", "rust", "rust", "python"] * 5)
        self.assertEqual([r["pair"] for r in rows], [i for i in range(1, 11) for _ in range(2)])
        for call in run.call_args_list:
            self.assertEqual(call.args[0][-1], "file.png")
            self.assertEqual(call.args[0][:3], ["taskset", "-c", "1,2"])
