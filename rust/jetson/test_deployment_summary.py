import unittest

from deployment_summary import (
    latency_trend, parse_tegrastats, summarize_latency, summarize_power, summarize_thermals,
)


class DeploymentSummaryTests(unittest.TestCase):
    def test_parses_power_temperature_and_frequency(self):
        sample = parse_tegrastats(
            "12-04-2026 02:49:25 CPU [20%@1200,off,30%@1400] "
            "GR3D_FREQ 90%@[1300,1200] EMC_FREQ 40%@3199 cpu@60.5C "
            "gpu@62C cv0@-256C VDD_GPU_SOC 10000mW/9000mW "
            "VDD_CPU_CV 500mW/400mW VIN_SYS_5V0 12000mW/11000mW"
        )
        self.assertEqual(sample["power_w"]["VIN_SYS_5V0"], 12)
        self.assertEqual(sample["temperature_c"], {"cpu": 60.5, "gpu": 62, "cv0": None})
        self.assertEqual(sample["frequency_mhz"], {"cpu": 1300, "gpu": 1250, "emc": 3199})

    def test_latency_percentiles_and_throughput(self):
        stats = summarize_latency([100, 200, 300])
        self.assertEqual(stats["p50_ms"], 200)
        self.assertEqual(stats["p90_ms"], 280)
        self.assertEqual(stats["p99_ms"], 298)
        self.assertEqual(stats["min_ms"], 100)
        self.assertEqual(stats["max_ms"], 300)
        self.assertAlmostEqual(stats["inferences_per_second"], 5)

    def test_energy_uses_only_inference_windows_and_excludes_idle(self):
        rail = "VIN_SYS_5V0"
        samples = [{"time": t, "power_w": {rail: w}} for t, w in [
            (0, 4), (0.5, 20), (1, 30), (1.5, 50), (2, 5),
        ]]
        report = summarize_power(samples, [(0.75, 1.5)], 2)
        self.assertEqual(report[rail]["peak_w"], 30)
        self.assertAlmostEqual(report[rail]["average_w"], (20 * 0.25 + 30 * 0.5) / 0.75)
        self.assertAlmostEqual(report["vin_sys_5v0_joules_per_inference"], 10)
        self.assertIsNone(report["module_joules_per_inference"])

    def test_module_estimate_sums_simultaneous_rails_without_double_counting(self):
        samples = [
            {"time": 0, "power_w": {"VIN_SYS_5V0": 9, "VDD_GPU_SOC": 41, "VDD_CPU_CV": 1,
                                    "VDDQ_VDD2_1V8AO": 4}},
            {"time": 0.5, "power_w": {"VIN_SYS_5V0": 10, "VDD_GPU_SOC": 30, "VDD_CPU_CV": 2}},
        ]
        report = summarize_power(samples, [(0, 1)], 2)
        self.assertEqual(report["module_estimate"]["average_w"], 46.5)
        self.assertEqual(report["module_estimate"]["peak_w"], 51)
        self.assertEqual(report["module_joules_per_inference"], 23.25)

    def test_sustained_trend_compares_disjoint_time_windows(self):
        blocks = [{"end": stamp, "end_to_end_ms": values} for stamp, values in [
            (30, [100, 120]), (260, [1000]), (590, [140, 160]),
        ]]
        trend = latency_trend(blocks, 0, 600)
        self.assertEqual(trend["first"]["p50_ms"], 110)
        self.assertEqual(trend["last"]["p50_ms"], 150)
        self.assertEqual(trend["p50_change_ms"], 40)

    def test_uses_jtop_for_sensor_missing_from_tegrastats(self):
        primary = [{"time": 1, "temperature_c": {"cpu": 60}}]
        jtop = [{"time": 1, "temperature_c": {"cpu": 61, "gpu": 63}}]
        report = summarize_thermals(primary, [(1, 2)], jtop)
        self.assertEqual(report["cpu"]["average"], 60)
        self.assertEqual(report["gpu"]["average"], 63)

    def test_missing_dla_temperature_is_offline(self):
        samples = [
            {"time": 0, "temperature_c": {"cpu": 40, "gpu": 39}},
            {"time": 1, "temperature_c": {"cpu": 60, "gpu": 62}},
            {"time": 2, "temperature_c": {"cpu": 80, "gpu": 81}},
        ]
        report = summarize_thermals(samples, [(1, 3)])
        self.assertEqual(report["cpu"], {"start": 40, "average": 70, "max": 80})
        self.assertEqual(report["cv0"], {"status": "offline"})


if __name__ == "__main__":
    unittest.main()
