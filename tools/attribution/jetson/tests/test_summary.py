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

    def test_separates_locked_clock_snapshot_from_continuous_sampling(self):
        ack = ("cpu0: Online=1 MinFreq=2201600 MaxFreq=2201600 CurrentFreq=2201600\n"
               "GPU MinFreq=1300500000 MaxFreq=1300500000 CurrentFreq=1300500000\n"
               "EMC MinFreq=204000000 MaxFreq=3199000000 CurrentFreq=3199000000 FreqOverride=1\n")
        samples = [
            summary.sensor({"time": 1, "tegrastats": "CPU [1%@2201] GR3D_FREQ 99%"}),
            summary.sensor({"time": 2, "tegrastats": "GR3D_FREQ 80%@[1300,1300] EMC_FREQ 17%@3199"}),
        ]
        self.assertEqual(summary.clock_evidence(ack, samples), {
            "ack_current_mhz": {"cpu": 2201.6, "gpu": 1300.5, "emc": 3199.0},
            "tegrastats_samples": {"cpu": 1, "gpu": 1, "emc": 1},
            "tegrastats_total": 2,
        })
