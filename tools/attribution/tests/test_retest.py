from importlib.util import find_spec
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools.attribution import desktop


class RetestTest(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(find_spec("tools.attribution.retest"))
        from tools.attribution import retest
        self.retest = retest

    def test_load_audit_marks_both_languages_and_preserves_cold_rounds(self):
        steps = [step for step in desktop.plan() if step.n == 1 and step.ep == "cuda"]
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory)
            for step in steps:
                path = source / step.name
                path.mkdir()
                spike = 5 if (step.language, step.round) in (("rust", 0), ("python", 2)) else 2
                (path / "result.json").write_text(json.dumps({
                    "host_samples": [
                        {"loadavg_1m": value, "seconds": index, "host_busy_usec": index * 3_000_000,
                         "container_cpu_usec": index * (1_000_000 if spike == 5 else 3_000_000)}
                        for index, value in enumerate((1, 2, spike))
                    ],
                }))
            with patch.object(desktop, "plan", return_value=steps):
                report = self.retest.audit(source, 1.5)

        warm = [row for row in report["loads"] if not row["round"]]
        self.assertEqual([(row["median"], row["maximum"], row["external"]["status"]) for row in warm],
                         [(2, 2, "within_threshold"), (2, 5, "high")])
        self.assertEqual(len(report["runs"]), 8)
        groups = [(run["round"], run["language"]) for run in report["runs"]]
        self.assertEqual(groups, [(0, "rust"), (0, "python"), (1, "python"), (1, "rust"),
                                  (2, "rust"), (2, "python"), (3, "python"), (3, "rust")])

    def test_idle_gate_requires_low_load_even_when_docker_is_idle(self):
        with (
            patch.object(desktop, "host_memory_kib", return_value=8 * desktop.GIB_KIB),
            patch.object(desktop.os, "getloadavg", side_effect=((5, 0, 0), (4, 0, 0))),
            patch.object(desktop.subprocess, "check_output", return_value="") as ps,
            patch.object(desktop, "sleep") as sleep,
        ):
            desktop.wait_for_host(8, max_load=4)
        self.assertEqual(ps.call_count, 1)
        sleep.assert_called_once()

    def test_missing_cpu_counters_select_entire_historical_matrix(self):
        steps = desktop.plan()
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory)
            for step in steps:
                path = source / step.name
                path.mkdir()
                (path / "result.json").write_text(json.dumps({
                    "host_samples": [{"seconds": 0, "loadavg_1m": 1},
                                     {"seconds": 1, "loadavg_1m": 2}],
                }))
            report = self.retest.audit(source)
        self.assertTrue(all(row["external"]["status"] == "unverified" for row in report["loads"]))
        self.assertEqual({row["reason"] for row in report["runs"]}, {"unverified"})
        names = {desktop.Run(**{key: row[key] for key in ("language", "ep", "n", "round")}).name
                 for row in report["runs"]}
        self.assertEqual(names, {step.name for step in steps})
        self.assertEqual(sum(row["round"] == 0 for row in report["runs"]), 24)
        self.assertEqual(sum(row["round"] > 0 for row in report["runs"]), 72)
        self.assertIn("未驗證", self.retest.load_table(report))

    def test_completed_run_audit_labels_retest_results_separately(self):
        self.assertTrue(callable(getattr(self.retest, "render_cpu_audit", None)))
        report = {"loads": []}
        original = self.retest.render_cpu_audit(report, title="重測前的原始跑次 CPU 稽核")
        observed = self.retest.render_cpu_audit(report, title="已完成的重測跑次 CPU 稽核")
        self.assertTrue(original.startswith("## 重測前的原始跑次 CPU 稽核\n\n"))
        self.assertTrue(observed.startswith("## 已完成的重測跑次 CPU 稽核\n\n"))

    def test_historical_load_and_tail_are_reported_without_attributing_interference(self):
        steps = [step for step in desktop.plan()
                 if step.n == 2 and step.ep == "cuda-tf32" and step.round == 0]
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory)
            for step in steps:
                path = source / step.name
                path.mkdir()
                (path / "result.json").write_text(json.dumps({
                    "host_samples": [{"seconds": 0, "loadavg_1m": 2}, {"seconds": 1, "loadavg_1m": 12}],
                    "statistics": {"end_to_end_ms": {"p50_ms": 200, "p99_ms": 900}},
                }))
            with patch.object(desktop, "plan", return_value=steps):
                report = self.retest.audit(source, 4)
        self.assertTrue(all(row["tail"] for row in report["loads"]))
        self.assertTrue(all(row["external"]["status"] == "unverified" for row in report["loads"]))
        self.assertEqual({row["reason"] for row in report["runs"]}, {"unverified"})

    def test_retest_preserves_results_when_load_rises_and_records_qualification(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "retest"
            submitted = []

            def fake_measure(step, command, destination, *, resume, require_window):
                submitted.append((resume, require_window))
                destination.mkdir()
                (destination / "result.json").write_text(json.dumps({
                    "host_samples": [
                        {"seconds": index, "loadavg_1m": value, "host_busy_usec": index * 8_000_000,
                         "container_cpu_usec": index * 3_000_000}
                        for index, value in enumerate((2, 6, 4))
                    ],
                }))

            report = {"external_cores_threshold": 4, "runs": [
                {"language": "python", "ep": "cuda", "n": 1, "round": 0, "reason": "external_cpu"},
            ]}
            with (patch.object(desktop, "LOCK", root / "lock"),
                  patch.object(desktop, "run_measurement", side_effect=fake_measure)):
                self.retest.execute_plan(report, root / "original", output, root, root / "contexts")
            self.assertEqual(submitted, [(True, True)])
            result, = output.glob("*/result.json")
            self.assertIn("retest", json.loads(result.read_text()))
            self.assertEqual(json.loads(result.read_text())["retest"], {
                "reason": "external_cpu",
                "external": {"status": "high", "coverage_seconds": 2, "wall_seconds": 2,
                             "mean_cores": 5, "max_cores": 5, "threshold_cores": 4},
            })

    def test_unverified_plan_can_run_without_an_external_cpu_cutoff(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            destination = root / "retest" / desktop.Run("rust", "cuda", 1, 0).name

            def fake_measure(step, command, output, *, resume, require_window):
                self.assertTrue(resume)
                self.assertTrue(require_window)
                output.mkdir()
                samples = [{"seconds": n, "host_busy_usec": n * 2_000_000,
                            "container_cpu_usec": n * 1_000_000} for n in (0, 1)]
                (output / "result.json").write_text(json.dumps({"host_samples": samples}))

            report = {"external_cores_threshold": None, "runs": [
                {"language": "rust", "ep": "cuda", "n": 1, "round": 0, "reason": "unverified"},
            ]}
            with (patch.object(desktop, "LOCK", root / "lock"),
                  patch.object(desktop, "run_measurement", side_effect=fake_measure)):
                worker = root / "worker"
                worker.write_bytes(b"worker")
                self.retest.execute_plan(report, root / "original", destination.parent,
                                         root, root / "contexts", rust_binary=worker)
            result = json.loads((destination / "result.json").read_text())["retest"]
            self.assertEqual(result["reason"], "unverified")
            self.assertEqual(result["external"]["status"], "observed")
