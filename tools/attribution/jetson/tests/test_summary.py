import unittest

from tools.attribution.jetson import summary


class SummaryTest(unittest.TestCase):
    def test_interval_uses_independent_paired_differences(self):
        actual = summary.interval([1, 2, 3])
        self.assertEqual(actual["mean"], 2)
        self.assertAlmostEqual(actual["ci95"][0], -0.48413787, places=4)
        self.assertIsNone(summary.interval([3])["ci95"])

    def test_tegrastats_keeps_reported_input_rail_and_exact_timestamp(self):
        sample = summary.sensor({
            "time": 15.25,
            "tegrastats": "12-08-2026 10:00:00 VDD_IN 45000mW/44000mW VDD_GPU_SOC 12400mW/10000mW",
            "mem_available_kib": 512,
            "cooling": {},
        })
        self.assertEqual(sample["time"], 15.25)
        self.assertEqual(sample["power_w"], {"VDD_IN": 45.0, "VDD_GPU_SOC": 12.4})
