import unittest

from summary import summarize


class SummaryTests(unittest.TestCase):
    def test_pools_samples_by_prompt_count_and_applies_threshold_per_case(self):
        rows = [
            {"n": 1, "agreement": 0.999, "end_to_end_ms": [1, 2, 100]},
            {"n": 1, "agreement": 0.998, "end_to_end_ms": [3, 4, 5]},
            {"n": 2, "agreement": 1.0, "end_to_end_ms": [7, 8, 9]},
        ]
        self.assertEqual(summarize(rows), {
            1: {"cases": 2, "passing": 1, "min_agreement": 0.998, "median_ms": 3.5},
            2: {"cases": 1, "passing": 1, "min_agreement": 1.0, "median_ms": 8},
        })


if __name__ == "__main__":
    unittest.main()
