import json
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest

from tools.attribution import desktop


def run_directory(root, language, round_number):
    step = desktop.Run(language, "cuda", 1, round_number)
    destination = root / step.name
    destination.mkdir()
    return destination


class DesktopReportTest(unittest.TestCase):
    def test_power_gap_uses_csv_precision_at_epoch_scale(self):
        before = self.report.gpu_timestamp("2026/12/08 09:41:44.646", 0)
        at_limit = self.report.gpu_timestamp("2026/12/08 09:41:44.746", 0)
        above_limit = self.report.gpu_timestamp("2026/12/08 09:41:44.747", 0)
        energy = self.report.power_integral([(before, 100), (at_limit, 100)],
                                            before, at_limit, max_gap=0.1)
        self.assertIsNotNone(energy)
        self.assertAlmostEqual(energy, 10, places=4)
        self.assertIsNone(self.report.power_integral([(before, 100), (above_limit, 100)],
                                                     before, above_limit, max_gap=0.1))

    def setUp(self):
        self.assertTrue((Path(desktop.__file__).parent / "desktop_report.py").is_file())
        from tools.attribution import desktop_report
        self.report = desktop_report
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_recomputes_latency_and_marks_incomplete_cold_rounds(self):
        warm = run_directory(self.root, "python", 0)
        (warm / "result.json").write_text(json.dumps({
            "warmup": 5,
            "statistics": {
                "end_to_end_ms": {"samples_ms": [31, 11, 21], "p50_ms": 999},
                "session_ms": {"samples_ms": [30, 10, 20]},
            },
        }))
        for round_number, seconds in ((1, 6), (3, 10)):
            cold = run_directory(self.root, "python", round_number)
            (cold / "result.json").write_text(json.dumps({
                "first_inference_seconds": seconds,
                "inference_seconds": 0.5,
                "idle_rss_bytes": 20 * 1024**2,
                "inference_peak_rss_bytes": 30 * 1024**2,
            }))
        run_directory(self.root, "rust", 0)

        report = self.report.render(self.root)
        self.assertIn("| python | cuda | 1 | 5 | 3 | 21 / 29 / 30.8 | 20 / 28 / 29.8 |", report)
        self.assertIn("| python | cuda | 1 | 2/3 | 6 / 10 | 8 | 0.5 | 20 | 30 |", report)
        self.assertIn("| rust | cuda | 1 | 缺結果 |", report)
        self.assertIn("| rust | cuda-tf32 | 1 | 未執行 |", report)

    def test_gpu_summary_selects_window_and_integrates_only_inference_time(self):
        warm = run_directory(self.root, "python", 0)
        cold = run_directory(self.root, "python", 1)
        header = ("timestamp, index, power.draw [W], temperature.gpu, "
                  "clocks.current.sm [MHz], clocks.current.memory [MHz]\n")
        warm_csv = header + (
            "2026/12/07 00:00:00.000, 0, 10 W, 10, 50 MHz, [N/A]\n"
            "2026/12/07 00:00:00.500, 0, 30 W, 40, 100 MHz, [N/A]\n"
            "2026/12/07 00:00:01.000, 0, 50 W, 44, 300 MHz, [N/A]\n"
            "2026/12/07 00:00:01.500, 0, 70 W, 90, 700 MHz, [N/A]\n"
        )
        (warm / "gpu-samples.csv").write_text(warm_csv)
        epoch = datetime(2026, 12, 7, tzinfo=timezone.utc).timestamp()
        (warm / "result.json").write_text(json.dumps({
            "warmup": 5,
            "statistics": {key: {"samples_ms": [500, 500]}
                           for key in ("end_to_end_ms", "session_ms")},
            "inference_window": {
                "start_unix_seconds": epoch + 0.25, "end_unix_seconds": epoch + 1.25,
                "inferences": 2, "gpu_timestamp_offset_minutes": 0,
            },
        }))
        (cold / "gpu-samples.csv").write_text(
            header + "2026/12/07 00:01:00.000, 0, 60 W, 50, 500 MHz, 700 MHz\n")

        report = self.report.render(self.root)
        self.assertIn("| python | cuda | 1 | 延遲 | 2 | 40 / 50 (2) | 42 / 44 (2) | 200 / 300 (2) | — | 20 (2) |", report)
        self.assertIn("| python | cuda | 1 | 冷啟動 | 0 | — | — | — | — | — | 缺推論時間戳 1", report)
        self.assertEqual((warm / "gpu-samples.csv").read_text(), warm_csv)

    def test_energy_requires_bracketing_without_interpolating_missing_power(self):
        epoch = datetime(2026, 12, 7, tzinfo=timezone.utc).timestamp()
        self.assertTrue(callable(getattr(self.report, "infer_gpu", None)))
        directory = run_directory(self.root, "python", 0)
        (directory / "result.json").write_text(json.dumps({"inference_window": {
            "start_unix_seconds": epoch + 0.1, "end_unix_seconds": epoch + 0.9,
            "inferences": 1, "gpu_timestamp_offset_minutes": 0,
        }}))
        (directory / "gpu-samples.csv").write_text(
            "timestamp,power.draw [W],temperature.gpu\n"
            "2026/12/07 00:00:00.000,N/A,40\n"
            "2026/12/07 00:00:00.500,50,41\n"
            "2026/12/07 00:00:01.000,60,42\n"
        )
        metrics = self.report.infer_gpu(directory)
        self.assertEqual(metrics["values"]["power.draw"], [50])
        self.assertIsNone(metrics["joules"])
        self.assertEqual(metrics["status"], "功耗覆蓋不足")
