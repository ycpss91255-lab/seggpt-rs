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

    def test_pinned_cells_run_on_the_selected_cores(self):
        cell = protocol.Cell("matrix", "cuda", 1, "warm", 1, "rust", "rust")
        self.assertEqual(runner.command(cell, Path("/m"), Path("/b"), [5, 7])[:4], ["taskset", "-c", "5,7", "/b"])
        self.assertEqual(runner.command(cell._replace(suite="timing"), Path("/m"), Path("/b"), [5, 7])[0], "/b")

    def test_library_cache_sums_the_files_loaded_by_the_audited_process(self):
        with TemporaryDirectory() as root:
            root = Path(root)
            (root / "a.so").write_bytes(b"x" * 5000)
            (root / "b.so").write_bytes(b"x" * 10)
            self.assertEqual(runner.library_cache([root / "a.so", root / "b.so", root / "gone.so"]),
                             {"files": 2, "resident": 3, "total": 3})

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

    def test_startup_cache_does_not_use_the_shared_core_audit(self):
        with TemporaryDirectory() as root:
            path = Path(root) / "audit-cuda-n1-cold-shared-p1-python"
            path.mkdir()
            (path / "result.json").write_text('{"shared_objects": ["shared.so"]}')
            cell = protocol.plan("startup")[0]
            self.assertEqual(runner.audited_libraries(Path(root) / cell.name, cell), [])

    def test_isolated_startup_and_separate_import_diagnostics(self):
        for cell in protocol.plan("startup"):
            if cell.language == "rust":
                continue
            cmd = runner.command(cell, Path("/m"), Path("/b"), [1])
            isolated = cell.variant in ("isolated", "lean", "tensors-lean")
            self.assertEqual("-I" in cmd, isolated)
            self.assertEqual("-S" in cmd, isolated)
            self.assertNotIn("-X", cmd)
            self.assertEqual(cmd[-4:-1], [cell.ep, "1", "cold"])
        self.assertTrue(hasattr(runner, "import_diagnostics"))

    def test_import_diagnostics_keep_one_log_per_python_variant(self):
        from unittest.mock import patch

        with TemporaryDirectory() as root, patch.object(runner.subprocess, "run") as run:
            run.return_value.stderr = "import time: example\nother\n"
            runner.import_diagnostics(Path(root), Path("/m"), Path("/b"), [1])
            logs = list(Path(root).glob("imports-*/importtime.log"))
            self.assertEqual(len(logs), 9)
            self.assertTrue(all(p.read_text() == "import time: example\n" for p in logs))
            self.assertTrue(all("importtime" in call.args[0] for call in run.call_args_list))
