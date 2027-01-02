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


class HttpLabelTest(unittest.TestCase):
    def test_service_and_driver_use_host_label_and_override(self):
        from pathlib import Path
        from unittest.mock import patch
        from tools.attribution import desktop, round2_m1
        for host, override, expected in (("desktop", None, "i31"), ("jetson", None, "i46"),
                                         ("jetson", "i46-test", "i46-test")):
            env = {"SEGGPT_LOCAL_LABEL": override} if override else {}
            with patch.object(desktop, "HOST", host), patch.dict("os.environ", env, clear=True):
                for cls in (round2_m1.Run, round2_m6.Run):
                    for language in ("python", "rust"):
                        step = cls(language, "cuda", 1, 2, 1)
                        for args in (round2_m6.service(step, Path("model"), "0-3"),
                                     round2_m6.driver(step, Path("body"), "4-5", [])):
                            labels = [a for a in args if a.startswith("seggpt.local=")]
                            self.assertEqual(labels, [f"seggpt.local={expected}"])

    def test_watched_uses_one_label_and_verifies_original_owner_on_cleanup(self):
        import json
        from pathlib import Path
        from unittest.mock import patch
        from tools.attribution import desktop
        with patch.object(desktop, "HOST", "jetson"), patch.dict("os.environ", {"SEGGPT_LOCAL_LABEL": "i46-test"}), \
                patch.object(desktop.subprocess, "run") as run:
            step = round2_m6.Run("python", "cuda", 1, 1, 1)
            args = round2_m6.driver(step, Path("body"), "4-5", [])
            with desktop.watched(args, seconds=90) as (cmd, stop):
                labels = [a for a in cmd if a.startswith("seggpt.local=")]
                self.assertEqual(labels, ["seggpt.local=i46-test"])
                cid = Path(cmd[cmd.index("--cidfile") + 1])
                cid.write_text("c" * 64)
                token = next(a.split("=", 1)[1] for a in cmd if a.startswith("seggpt.run="))
                info = {"Name": "/" + step.name + "-driver", "Id": "c" * 64,
                        "Config": {"Labels": {"seggpt.local": "i31", "seggpt.run": token}}}
                run.return_value.returncode = 0
                run.return_value.stdout = json.dumps([info])
                with self.assertRaises(RuntimeError):
                    stop()
                self.assertEqual(run.call_args.args[0][1], "inspect")
                info["Config"]["Labels"]["seggpt.local"] = "i46-test"
                run.return_value.stdout = json.dumps([info])
                desktop.os.environ["SEGGPT_LOCAL_LABEL"] = "changed"
            self.assertEqual(run.call_args.args[0][1], "stop")

    def test_existing_round2_command_label_cannot_override_jetson_owner(self):
        from tools.attribution import desktop
        from unittest.mock import patch
        with patch.object(desktop, "HOST", "jetson"), patch.dict("os.environ", {}, clear=True):
            cmd = desktop.container("test")
            cmd[2:2] = ["--label", "seggpt.local=i31"]
            with desktop.watched(cmd, seconds=90) as (actual, _):
                self.assertEqual([a for a in actual if a.startswith("seggpt.local=")], ["seggpt.local=i46"])
