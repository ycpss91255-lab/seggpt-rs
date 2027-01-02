import unittest

from tools.attribution import round2_m1


class HttpMatrixTest(unittest.TestCase):
    def test_runs_ninety_six_processes_and_alternates_first_language(self):
        runs = round2_m1.plan()
        self.assertEqual(len(runs), 96)
        orders = {}
        for first, second in zip(runs[::2], runs[1::2]):
            self.assertEqual(first.setting, second.setting)
            orders.setdefault(first.setting, []).append(first.language)
        self.assertEqual(len(orders), 16)
        for order in orders.values():
            self.assertNotEqual(order[0], order[1])
            self.assertEqual(order[0], order[2])

    def test_uses_a_common_load_below_the_slower_pilot(self):
        self.assertEqual(round2_m1.common_rate([5, 2]), 1.6)
        with self.assertRaises(ValueError):
            round2_m1.common_rate([5, 0])

    def test_summary_keeps_error_rate_peak_rss_and_missing_gpu_status(self):
        import json
        from pathlib import Path
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            (target / "result.json").write_text(json.dumps({
                "rss": [{"rss_kib": 10}, {"rss_kib": 20}],
                "minutes": [{"offered": 8, "errors": 2}],
            }))
            result = round2_m1.summarize(target)
            self.assertEqual(result["error_rate"], 0.25)
            self.assertEqual(result["rss_peak_kib"], 20)
            self.assertTrue(result["gpu"]["status"])

    def test_invalid_pilot_rate_never_becomes_formal_rate(self):
        for value in (float("nan"), float("inf"), 0.0001):
            with self.assertRaises(ValueError):
                round2_m1.common_rate([2, value])

    def test_only_use_rss_samples_in_request_window(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            result = {"inference_window": {"start_unix_seconds": 100, "end_unix_seconds": 160},
                      "rss": [{"unix": 99, "rss_kib": 500}, {"unix": 100, "rss_kib": 11},
                              {"unix": 159, "rss_kib": 20}, {"unix": 160, "rss_kib": 300}],
                      "minutes": [{"offered": 10, "errors": 1}]}
            (directory/"result.json").write_text(json.dumps(result))
            self.assertEqual(round2_m1.summarize(directory)["rss_peak_kib"], 20)

    def test_resume_rejects_changed_offered_rate(self):
        self.assertTrue(hasattr(round2_m1, "freeze_rate"))
        from pathlib import Path
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as tmp:
            group = Path(tmp)
            self.assertEqual(round2_m1.freeze_rate(group, [4, 5]), 3.2)
            self.assertEqual(round2_m1.freeze_rate(group, [4, 5]), 3.2)
            with self.assertRaises(ValueError):
                round2_m1.freeze_rate(group, [3, 5])

    def test_load_settings_are_explicit_validated_and_isolated(self):
        self.assertTrue(hasattr(round2_m1, "parse_args"))
        from unittest.mock import patch
        import io
        base = ["--data", ".", "--models", ".", "--contexts", ".", "--output", "."]
        closed = round2_m1.parse_args(base + ["--mode", "fixed-concurrency", "--parallel", "2", "5"])
        rate = round2_m1.parse_args(base + ["--rate", "4.5", "--parallel", "2"])
        auto = round2_m1.parse_args(base)
        steps = round2_m1.plan(closed.parallel)
        self.assertEqual({s.parallel for s in steps}, {2, 5})
        self.assertEqual(rate.rate, 4.5)
        self.assertEqual(len({round2_m1.group_path(args, steps[0]) for args in (auto, closed, rate)}), 3)
        for invalid in (["--mode", "fixed-concurrency", "--rate", "1"], ["--rate", "nan"],
                        ["--rate", "-1"], ["--parallel", "0"], ["--parallel", "1", "1"]):
            with patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit):
                round2_m1.parse_args(base + invalid)

    def test_explicit_load_bypasses_pilot_for_both_languages(self):
        from unittest.mock import patch
        from tempfile import TemporaryDirectory
        from tools.attribution import round2_m6
        for flags, expected in ((["--mode", "fixed-concurrency"], None), (["--rate", "1.25"], 1.25)):
            with TemporaryDirectory() as tmp, patch.object(round2_m6, "run_one") as run, \
                    patch.object(round2_m6, "request", return_value=b"x"), \
                    patch.object(round2_m1, "summarize", return_value={}), \
                    patch.object(round2_m1.desktop, "write_json"), \
                    patch("sys.argv", ["m1", "--data", ".", "--models", ".", "--contexts", ".",
                                       "--output", tmp, "--parallel", "3", *flags]):
                try:
                    round2_m1.main()
                except SystemExit as error:
                    self.fail(f"M1 參數解析失敗 {error}")
                self.assertEqual(run.call_count, 24)
                for call in run.call_args_list:
                    self.assertEqual(call.args[0].parallel, 3)
                    self.assertEqual(call.kwargs["rate"], expected)
                    self.assertEqual(call.kwargs["duration"], 60)

    def test_multi_worker_variants_match_pilots_and_use_distinct_ports(self):
        from pathlib import Path
        from unittest.mock import patch
        from tools.attribution import round2_m6
        args = ["--data", ".", "--models", ".", "--contexts", ".", "--output", ".", "--workers", "2"]
        try:
            parsed = round2_m1.parse_args(args)
        except SystemExit as error:
            self.fail(f"缺少 worker 參數 {error}")
        steps = round2_m1.plan([3], parsed.workers)
        self.assertIn("w2", str(round2_m1.group_path(parsed, steps[0])))
        with patch.object(round2_m6.desktop, "HOST", "jetson"):
            for step in steps[:2]:
                self.assertEqual(step.workers, 2)
                names = set()
                for i in range(2):
                    cmd = round2_m6.service(step, Path("model.onnx"), "0-3", index=i)
                    self.assertEqual(cmd[cmd.index("--network") + 1], "host")
                    self.assertIn(f"SEGGPT_HTTP_BIND=127.0.0.1:{8888+i}", cmd)
                    names.add(cmd[cmd.index("--name") + 1])
                    if step.language == "python":
                        self.assertIn("SEGGPT_WORKSPACE=/ws", cmd)
                self.assertEqual(len(names), 2)
                driver = round2_m6.driver(step, Path("body"), "4-5", [])
                self.assertEqual(driver[driver.index("--network") + 1], "host")

    def test_workers_reject_invalid_counts(self):
        from unittest.mock import patch
        import io
        self.assertTrue(hasattr(round2_m1.Run, "workers"))
        for count in ("0", "-1", "65536"):
            with patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit):
                round2_m1.parse_args(["--data", ".", "--models", ".", "--contexts", ".", "--output", ".",
                                      "--workers", count])

    def test_pilot_and_measured_services_share_worker_count(self):
        import json
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from tools.attribution import round2_m6
        calls = []
        def fake_run(step, model, data, target, *, rate, duration):
            calls.append((step.workers, rate, duration))
            target.mkdir(parents=True, exist_ok=True)
            (target / "result.json").write_text(json.dumps({"minutes": [{"completed_per_second": 2}]}))
        with TemporaryDirectory() as tmp, patch.object(round2_m6, "run_one", side_effect=fake_run), \
                patch.object(round2_m6, "request", return_value=b"x"), \
                patch.object(round2_m1, "summarize", return_value={}), \
                patch("sys.argv", ["m1", "--data", ".", "--models", ".", "--contexts", ".",
                                   "--output", tmp, "--parallel", "2", "--workers", "3"]):
            round2_m1.main()
        self.assertEqual(calls.count((3, 6, 10)), 8)
        self.assertEqual(calls.count((3, 1.6, 60)), 24)

    def test_host_port_conflict_stops_before_service_start(self):
        from unittest.mock import patch
        from tools.attribution import round2_m6
        self.assertTrue(hasattr(round2_m6, "check_ports"))
        with patch("socket.socket") as socket:
            bind = socket.return_value.__enter__.return_value.bind
            bind.side_effect = [None, OSError("occupied")]
            with self.assertRaises(OSError):
                round2_m6.check_ports(2)
            self.assertEqual([call.args[0][1] for call in bind.call_args_list], [8888, 8889])

    def test_summary_includes_load_configuration_and_worker_dispatch(self):
        import json
        from tempfile import TemporaryDirectory
        from pathlib import Path
        with TemporaryDirectory() as tmp:
            target = Path(tmp)
            raw = {"rss": [{"rss_kib": 42}], "mode": "fixed-rate", "parallel": 4, "workers": 2,
                   "rate": 2.5, "duration_seconds": 60,
                   "samples": [{"worker": 0, "status": 200}, {"worker": 1, "status": 500},
                               {"worker": 0, "status": 200}, {"status": "client-capacity"}],
                   "minutes": [{"offered": 4, "errors": 2, "completed_per_second": 2 / 60}]}
            (target / "result.json").write_text(json.dumps(raw))
            row = round2_m1.summarize(target)
            for field in ("mode", "parallel", "workers", "rate", "duration_seconds"):
                self.assertEqual(row.get(field), raw[field])
            self.assertEqual(row["dispatched_by_worker"], [2, 1])
            self.assertEqual(row["error_rate"], 0.5)
            self.assertEqual(row["completed_per_second"], 2 / 60)
            raw["minutes"] = [{"offered": 0, "errors": 0}]
            raw["samples"] = []
            (target / "result.json").write_text(json.dumps(raw))
            self.assertIsNone(round2_m1.summarize(target)["error_rate"])
