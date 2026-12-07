import json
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

    def test_gpu_summary_preserves_phase_and_omits_unavailable_values(self):
        warm = run_directory(self.root, "python", 0)
        cold = run_directory(self.root, "python", 1)
        header = ("timestamp, index, power.draw [W], temperature.gpu, "
                  "clocks.current.sm [MHz], clocks.current.memory [MHz]\n")
        warm_csv = header + (
            "2026/12/07 00:00:00.000, 0, 10.0 W, 40, 100 MHz, [N/A]\n"
            "2026/12/07 00:00:00.500, 0, 30.0 W, 44, 300 MHz, [N/A]\n"
        )
        (warm / "gpu-samples.csv").write_text(warm_csv)
        (cold / "gpu-samples.csv").write_text(
            header + "2026/12/07 00:01:00.000, 0, 60 W, 50, 500 MHz, 700 MHz\n")

        report = self.report.render(self.root)
        self.assertIn("| python | cuda | 1 | 延遲 | 2 | 20 / 30 (2) | 42 / 44 (2) | 200 / 300 (2) | — |", report)
        self.assertIn("| python | cuda | 1 | 冷啟動 | 1 | 60 / 60 (1) | 50 / 50 (1) | 500 / 500 (1) | 700 / 700 (1) |", report)
        self.assertEqual((warm / "gpu-samples.csv").read_text(), warm_csv)
