import unittest

from tools.attribution import sampling


class LatencyTest(unittest.TestCase):
    def test_retains_raw_order_and_interpolates_percentiles(self):
        self.assertEqual(sampling.latency([90, 0, 30]), {
            "samples_ms": [90, 0, 30], "count": 3, "p50_ms": 30,
            "p90_ms": 78, "p99_ms": 88.8,
        })

    def test_empty_samples_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "沒有延遲樣本"):
            sampling.latency([])

    def test_load_summary_retains_measurement_boundaries(self):
        self.assertEqual(sampling.load_summary(2, [5, 3], 4), {
            "before": 2, "during": [5, 3], "during_mean": 4,
            "during_max": 5, "after": 4,
        })
