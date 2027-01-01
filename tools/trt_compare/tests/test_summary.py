import json
from pathlib import Path
import tempfile
import unittest

from tools.trt_compare import summary


BUILD_LOG = """100.000\t[01/01/2027-00:32:43] [I] [TRT] [MemUsageStats] Peak memory usage of TRT CPU/GPU memory allocators: CPU 2841 MiB, GPU 4396 MiB
100.100\t[01/01/2027-00:32:43] [I] Created engine with size: 1414.25 MiB
100.200\t[01/01/2027-00:32:43] [I] Engine built in 150.5 sec.
"""
FAILED_LOG = """100.000\t[01/01/2027-00:32:43] [E] Error[10]: IBuilder::buildSerializedNetworkToStream: Error Code 10: Internal Error (Could not find any implementation for node /model/patch_embed/proj/Conv.)
100.100\t[01/01/2027-00:32:43] [I] Created engine with size: 0 MiB
100.200\t[01/01/2027-00:32:43] [I] Engine built in 90.5 sec.
"""
RUN_LOG = """90.000\t[01/01/2027-00:32:48] [I] Created execution context with device memory size: 512.5 MiB
110.000\t[01/01/2027-00:32:49] [I] Timing trace has 4 queries over 8.0 s
"""


def telemetry(time, watts, ram=3000, overcurrent=0, alert="0"):
    return {"time": time, "gpu_hz": 1_300_000_000, "mem_available_kib": 1000,
            "cooling": {"gpu-throttle-alert": alert, "pwm-fan": "3"},
            "tegrastats": f"01-01-2027 08:21:06 RAM {ram}/62753MB CPU [37%@729,25%@731] "
                          f"GR3D_FREQ 99% cpu@46.8C tj@{46 + watts}C "
                          f"VDD_GPU_SOC {watts}000mW/1mW VDD_CPU_CV 2000mW/1mW "
                          f"VIN_SYS_5V0 3000mW/1mW oc1_event_cnt {overcurrent} oc2_event_cnt 0"}


class ParseTest(unittest.TestCase):
    def test_build_metrics_come_from_trtexec_log(self):
        self.assertEqual(summary.build_metrics(BUILD_LOG), {
            "build_seconds": 150.5, "engine_mib": 1414.25,
            "peak_cpu_mib": 2841, "peak_gpu_mib": 4396, "errors": []})

    def test_failed_build_keeps_the_error_and_has_no_engine_size(self):
        metrics = summary.build_metrics(FAILED_LOG)
        self.assertEqual(metrics["build_seconds"], 90.5)
        self.assertIsNone(metrics["engine_mib"])
        self.assertIn("/model/patch_embed/proj/Conv", metrics["errors"][0])

    def test_trace_window_excludes_engine_loading_and_warmup(self):
        self.assertEqual(summary.trace_window(RUN_LOG), (102.0, 110.0, 4))

    def test_telemetry_integrates_three_rails_only_inside_the_window(self):
        samples = [telemetry(90 + i * 0.5, 50 if i < 24 else 20) for i in range(40)]
        result = summary.telemetry_metrics(samples, 102, 109, count=14)
        self.assertAlmostEqual(result["module_w"], 25)
        self.assertAlmostEqual(result["joules_per_inference"], 12.5)
        self.assertEqual(result["gpu_mhz"]["average"], 1300)
        self.assertEqual(result["tj_c"]["max"], 66)

    def test_throttling_is_reported_from_counters_and_alerts(self):
        samples = [telemetry(0, 20), telemetry(0.5, 20, overcurrent=2, alert="1"), telemetry(1, 20)]
        result = summary.telemetry_metrics(samples, 0, 1.5, count=1)
        self.assertEqual(result["overcurrent_events"], 2)
        self.assertEqual(result["throttle_alerts"], ["gpu-throttle-alert"])

    def test_peak_ram_is_relative_to_the_first_sample(self):
        samples = [telemetry(0, 20), telemetry(0.5, 20, ram=9000), telemetry(1, 20, ram=4000)]
        result = summary.telemetry_metrics(samples, 0, 1.5, count=None)
        self.assertEqual((result["ram_peak_mib"], result["ram_increase_mib"]), (9000, 6000))
        self.assertIsNone(result["joules_per_inference"])


class AggregateTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.raw = Path(temporary.name)

    def cell(self, kind, n, repeat, version, log, status="complete", times=()):
        path = self.raw / f"{kind}-n{n}-r{repeat}-{version}"
        path.mkdir()
        (path / "result.json").write_text(json.dumps({
            "step": [kind, n, repeat, version], "status": status, "exit_code": 0,
            "started": 90, "finished": 111, "engine_bytes": 1, "before": {"meminfo_kib": {}}}))
        (path / "trtexec.log").write_text(log)
        (path / "signals.jsonl").write_text(
            "".join(json.dumps(telemetry(90 + i * 0.5, 20)) + "\n" for i in range(42)))
        if times:
            (path / "times.json").write_text(json.dumps([
                {"startComputeMs": 1000 * i, "latencyMs": ms, "computeMs": ms - 1}
                for i, ms in enumerate(times)]))

    def test_latency_pools_runs_and_reports_relative_change(self):
        for repeat in (1, 2):
            self.cell("latency", 1, repeat, "trt10", RUN_LOG, times=[100, 100, 100, 100])
            self.cell("latency", 1, repeat, "trt11", RUN_LOG, times=[90, 90, 90, 90])
        report = summary.summarize(self.raw)
        old = report["groups"]["latency-n1-trt10"]
        self.assertEqual((old["runs"], old["samples"]), (2, 8))
        self.assertEqual(old["latency_ms"]["p50_ms"], 100)
        self.assertEqual(old["compute_ms"]["p50_ms"], 99)
        self.assertEqual(old["run_p50_ms"], [100, 100])
        self.assertAlmostEqual(report["trt11_vs_trt10"]["latency-n1"]["latency_p50_percent"], -10)

    def test_builds_count_successes_and_failures(self):
        self.cell("build", 8, 1, "trt10", FAILED_LOG, status="failed")
        self.cell("build", 8, 2, "trt10", BUILD_LOG)
        group = summary.summarize(self.raw)["groups"]["build-n8-trt10"]
        self.assertEqual((group["runs"], group["succeeded"]), (2, 1))
        self.assertEqual(group["build_seconds"]["average"], 150.5)

    def test_sustained_run_compares_first_and_last_120_seconds(self):
        self.cell("sustain", 1, 1, "trt10", RUN_LOG, times=[100] * 300 + [110] * 300)
        cell = summary.summarize(self.raw)["cells"]["sustain-n1-r1-trt10"]
        self.assertEqual(cell["drift"]["first"]["p50_ms"], 100)
        self.assertEqual(cell["drift"]["last"]["p50_ms"], 110)


if __name__ == "__main__":
    unittest.main()
