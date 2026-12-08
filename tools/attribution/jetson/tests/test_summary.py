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

    def test_aligns_host_telemetry_while_preserving_system_sample_times(self):
        local = [{"time": 1.1, "mem_available_kib": 512, "cooling": {}}]
        host = [{"time": 1.4, "tegrastats": "RAM 1/2MB VDD_IN 45000mW/44000mW"},
                {"time": 9.0, "tegrastats": "RAM 1/2MB VDD_IN 47000mW/44000mW"}]
        reading = summary.align_telemetry(local, host, 1.0, 2.0)
        self.assertEqual([row["time"] for row in reading], [1.1, 1.4])
        self.assertEqual(reading[1]["power_w"], {"VDD_IN": 45.0})

    def test_pooled_percentiles_and_process_intervals_have_separate_counts(self):
        def rows(values):
            return [{"preprocess_ms": value, "session_ms": 1, "postprocess_ms": 1}
                    for value in values]
        actual = summary.aggregate_warm([rows([1, 2, 30]), rows([3, 4, 5])])
        self.assertEqual(actual["samples"], 6)
        self.assertEqual(actual["processes"], 2)
        self.assertEqual(actual["pooled_ms"]["end_to_end_ms"]["p50"], 5.5)
        self.assertEqual(actual["process_intervals_ms"]["end_to_end_ms"]["p50"]["mean"], 5.0)
