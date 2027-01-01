import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from tools.attribution.dgx import protocol, runner


class RunnerTest(unittest.TestCase):
    def test_commands_select_the_model_and_language_entry_point(self):
        cell = protocol.Cell("timing", "tensorrt", 2, "warm", 1, "rust", "")
        self.assertEqual(runner.command(cell, Path("/m"), Path("/b")),
                         ["/b", "--i35-worker", "tensorrt", "2", "warm", "/m/context_n2.onnx"])
        python = runner.command(cell._replace(language="python", ep="cuda-tf32"), Path("/m"), Path("/b"))
        self.assertEqual(python[1:], ["-m", "tools.attribution.dgx.worker", "cuda-tf32", "2", "warm",
                                      "/m/seggpt_n2.onnx"])

    def test_resume_keeps_complete_cells_and_archives_failed_attempts(self):
        with TemporaryDirectory() as root:
            cell = Path(root) / "cell"
            self.assertTrue(runner.pending(cell))
            cell.mkdir()
            (cell / "result.json").write_text(json.dumps({"status": "failed"}))
            self.assertTrue(runner.pending(cell))
            self.assertFalse(cell.exists())
            self.assertTrue((Path(root) / "cell.attempt-1" / "result.json").is_file())
            cell.mkdir()
            (cell / "result.json").write_text(json.dumps({"status": "complete"}))
            self.assertFalse(runner.pending(cell))

    def test_quiet_gate_waits_for_an_idle_machine_and_gives_up(self):
        readings = iter([(0.5, 0), (0.01, 30), (0.02, 0)])
        waits = []
        self.assertEqual(runner.wait_quiet(lambda: next(readings), waits.append, attempts=5),
                         {"cpu_busy": 0.02, "gpu_percent": 0, "waited": 2})
        with self.assertRaises(RuntimeError):
            runner.wait_quiet(lambda: (0.9, 0), waits.append, attempts=3)

    def test_file_cache_residency_reports_resident_and_total_pages(self):
        with TemporaryDirectory() as root:
            path = Path(root) / "model"
            path.write_bytes(b"x" * 10000)
            resident, total = runner.residency(path)
            self.assertEqual(total, 3)
            self.assertEqual(resident, 3)
