from pathlib import Path
import tempfile
import unittest

from tools.trt_compare import outputs


class OutputsTest(unittest.TestCase):
    def test_inputs_are_reproducible_and_match_the_n1_shape(self):
        with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
            for directory in (first, second):
                outputs.write_inputs(Path(directory))
            for name in ("images", "masks"):
                data = (Path(first) / f"{name}.bin").read_bytes()
                self.assertEqual(len(data), 4 * 3 * 896 * 448)
                self.assertEqual(data, (Path(second) / f"{name}.bin").read_bytes())

    def test_tensor_is_found_inside_the_exported_json(self):
        exported = [{"pred": {"dimensions": "1x3x1x2", "values": [[0, 1, 2], [3, 4, 5]]}}]
        self.assertEqual(outputs.tensor(exported, 6), [0, 1, 2, 3, 4, 5])

    def test_every_pair_reports_maximum_and_mean_difference(self):
        result = outputs.compare({"a": [0.0, 1.0], "b": [0.5, 1.0], "c": [0.0, 1.0]})
        self.assertEqual(result["a vs b"], {"max_abs": 0.5, "mean_abs": 0.25})
        self.assertEqual(result["a vs c"], {"max_abs": 0.0, "mean_abs": 0.0})
        self.assertEqual(len(result), 3)


if __name__ == "__main__":
    unittest.main()
