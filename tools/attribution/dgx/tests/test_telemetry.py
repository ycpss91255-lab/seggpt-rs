import unittest

from tools.attribution.dgx import telemetry


class TelemetryTest(unittest.TestCase):
    def test_gpu_rows_keep_receipt_time_and_mark_unsupported_fields_missing(self):
        row = telemetry.parse_gpu(
            "2027/01/01 00:36:23.214, 96, 40, 10.58, 2411, [N/A], P0, 0x0000000000000004", 12.5)
        self.assertEqual(row, {
            "time": 12.5, "driver_timestamp": "2027/01/01 00:36:23.214", "utilization_percent": 96.0,
            "temperature_c": 40.0, "power_w": 10.58, "sm_mhz": 2411.0, "graphics_mhz": None,
            "pstate": "P0", "clock_event_reasons": "0x0000000000000004"})
        self.assertIsNone(telemetry.parse_gpu("timestamp, utilization.gpu [%]", 1))
        self.assertIsNone(telemetry.parse_gpu("Unable to determine the device handle", 1))

    def test_energy_integrates_only_the_window_and_does_not_bridge_gaps(self):
        points = [{"time": t, "power_w": w} for t, w in ((0, 10), (1, 20), (2, 30), (10, 40), (11, 40))]
        result = telemetry.energy(points, 0.5, 11, 5)
        # 0.5–1 為 10 W，1–2 為 20 W，2–3 為 30 W，10–11 為 40 W，3–10 缺測。
        self.assertEqual(result["joules"], 95)
        self.assertEqual(result["joules_per_inference"], 19)
        self.assertEqual(result["coverage_fraction"], 3.5 / 10.5)
        self.assertEqual(result["peak_w"], 40)
        self.assertIsNone(telemetry.energy([], 0, 1, 1))

    def test_window_summarizes_clock_temperature_and_big_core_share(self):
        gpu = [{"time": t, "sm_mhz": mhz, "temperature_c": 50 + t, "utilization_percent": 90,
                "clock_event_reasons": reason}
               for t, mhz, reason in ((0, 100, "0x0"), (1, 2400, "0x0"), (2, 2000, "0x4"), (3, 2200, "0x4"))]
        system = [{"time": t, "load1": 1.0, "worker_cpu": cpu, "cpu_busy": 0.1}
                  for t, cpu in ((1, 19), (2, 3), (3, 15))]
        result = telemetry.window(gpu, system, 1, 3, big_cores={15, 19})
        self.assertEqual(result["sm_mhz"], {"median": 2200, "min": 2000, "max": 2400})
        self.assertEqual(result["temperature_c"]["max"], 53)
        self.assertEqual(result["clock_event_reasons"], {"0x0": 1, "0x4": 2})
        self.assertAlmostEqual(result["worker_big_core_fraction"], 2 / 3)
        self.assertEqual(result["load1"]["max"], 1.0)

    def test_cpu_busy_fraction_uses_counter_differences(self):
        before = "cpu  100 0 100 800 0 0 0 0 0 0\n"
        after = "cpu  110 0 110 880 0 0 0 0 0 0\n"
        self.assertAlmostEqual(telemetry.busy_fraction(before, after), 0.2)
