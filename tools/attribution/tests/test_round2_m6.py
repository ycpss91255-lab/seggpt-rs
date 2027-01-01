import unittest
from tools.attribution import round2_m6


class SustainedLoadTest(unittest.TestCase):
    def test_alternates_three_pairs_with_disjoint_cpu_sets(self):
        self.assertEqual([step.language for step in round2_m6.plan()],
                         ["python", "rust", "rust", "python", "python", "rust"])
        self.assertEqual(round2_m6.split_cpus({8, 10, 11, 20}), ("8,10", "11,20"))

    def test_gpu_minutes_use_only_points_within_the_load_window(self):
        self.assertEqual(round2_m6.gpu_minutes(
            [{"unix": 99, "temperature_c": 10, "sm_mhz": 900},
             {"unix": 100, "temperature_c": 40, "sm_mhz": 2200},
             {"unix": 150, "temperature_c": 60, "sm_mhz": 2400},
             {"unix": 160, "temperature_c": 70, "sm_mhz": 2000}], 100, 120),
            [{"second": 0, "temperature_c": 50, "sm_mhz": 2300},
             {"second": 60, "temperature_c": 70, "sm_mhz": 2000}])

    def test_driver_flags_keep_arrival_rate_and_concurrency_distinct(self):
        self.assertTrue(hasattr(round2_m6, "load_flags"))
        self.assertEqual(round2_m6.load_flags(None, 60, 4),
                         ["--fixed-concurrency", "--duration", "60", "--parallel", "4"])
        self.assertEqual(round2_m6.load_flags(2.5, 60, 4),
                         ["--rate", "2.5", "--duration", "60", "--parallel", "4"])

    def test_worker_pool_cleans_up_all_processes_on_partial_failure(self):
        from unittest.mock import MagicMock, patch
        from contextlib import contextmanager
        from pathlib import Path
        from tempfile import TemporaryDirectory
        self.assertTrue(hasattr(round2_m6, "service_pool"))
        stopped = []
        @contextmanager
        def watched(cmd, **kwargs):
            yield cmd, lambda: stopped.append(cmd[cmd.index("--name") + 1])
        step = round2_m6.Run("python", "cuda", 1, 3, 1, workers=2)
        with TemporaryDirectory() as tmp, patch.object(round2_m6.desktop, "watched", watched), \
                patch.object(round2_m6, "start_pid", side_effect=[1, RuntimeError("failed")]), \
                patch.object(round2_m6.subprocess, "Popen", return_value=MagicMock()):
            with self.assertRaisesRegex(RuntimeError, "failed"):
                with round2_m6.service_pool(step, Path("model"), "0-3", Path(tmp), 60):
                    self.fail("不應進入量測")
        self.assertEqual(len(set(stopped)), 2)

    def test_rss_sample_sums_all_worker_processes(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        self.assertTrue(hasattr(round2_m6, "worker_rss"))
        with TemporaryDirectory() as tmp:
            for pid in (11, 12):
                proc = Path(tmp) / str(pid)
                proc.mkdir()
                (proc / "status").write_text(f"VmRSS: {pid} kB\n")
            row = round2_m6.worker_rss([11, 12], Path(tmp))
            self.assertEqual(row["rss_kib"], 23)
            self.assertEqual(row["workers_kib"], [11, 12])
