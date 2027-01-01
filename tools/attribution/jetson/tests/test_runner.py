import unittest

from tools.attribution.jetson import runner


class RunnerTest(unittest.TestCase):
    def test_rejects_partial_interrupted_and_short_sustained_attempts(self):
        def events(count, finish):
            return [{"event": "ready", "time": 0}, {"event": "begin", "time": 1},
                    *[{"event": "sample", "time": 1 + idx} for idx in range(count)],
                    {"event": "done", "time": finish}]

        self.assertTrue(runner.complete("warm", 0, events(100, 101)))
        self.assertFalse(runner.complete("warm", 0, events(99, 101)))
        self.assertFalse(runner.complete("warm", 137, events(100, 101)))
        self.assertTrue(runner.complete("cold", 0, events(1, 2)))
        self.assertFalse(runner.complete("sustain", 0, events(500, 599)))
        self.assertTrue(runner.complete("sustain", 0, events(601, 601)))
        self.assertFalse(runner.complete("cold", 0, events(1, 2)[1:]))

    def test_clock_windows_retains_only_a_fresh_acknowledgement(self):
        self.assertFalse(runner.fresh_ack(20, 19, False))
        self.assertFalse(runner.fresh_ack(20, 21, True))
        self.assertTrue(runner.fresh_ack(20, 21, False))

    def test_host_telemetry_line_preserves_timestamp_and_fields(self):
        self.assertEqual(runner.host_reading("125.12345\tRAM 1/2MB VDD_IN 40000mW/39000mW\n"),
                         {"time": 125.12345, "tegrastats": "RAM 1/2MB VDD_IN 40000mW/39000mW"})
        self.assertIsNone(runner.host_reading("diagnostic without a timestamp\n"))

    def test_selection_filters_ep_n_and_modes_without_reordering_pairs(self):
        steps = [("cuda", 1, "warm", 1, "python"), ("cuda", 1, "warm", 1, "rust"),
                 ("cuda", 1, "cold", 1, "python"), ("cuda", 1, "sustain", 1, "rust"),
                 ("cuda", 8, "warm", 2, "rust"), ("tensorrt", 8, "warm", 2, "python")]
        self.assertEqual(runner.select(steps), steps)
        self.assertEqual(runner.select(steps, modes={"warm", "cold"}, ns={1}),
                         steps[:3])
        self.assertEqual(runner.select(steps, ep="cuda", ns={1, 8}, modes={"warm"}),
                         [steps[0], steps[1], steps[4]])

    def test_utmp_users_are_parsed_from_the_glibc_record_layout(self):
        import struct

        def record(kind, user, line):
            data = bytearray(384)
            struct.pack_into("<hxxi32s4s32s", data, 0, kind, 100, line.encode(), b"ts/0", user.encode())
            return bytes(data)

        raw = record(7, "cyc", "pts/0") + record(8, "gone", "pts/1") + record(7, "alice", "pts/2")
        self.assertEqual(runner.login_users(raw), ["cyc", "alice"])

    def test_host_check_flags_other_cpu_and_other_users(self):
        samples = [
            {"time": 0.0, "host_busy_ticks": 0, "worker_ticks": 0, "loadavg_1m": 1.0, "users": ["cyc"]},
            {"time": 1.0, "host_busy_ticks": 150, "worker_ticks": 120, "loadavg_1m": 1.2, "users": ["cyc"]},
            {"time": 2.0, "host_busy_ticks": 300, "worker_ticks": 240, "loadavg_1m": 1.3, "users": ["cyc"]},
        ]
        check = runner.host_check(samples, ticks_per_second=100, own_user="cyc")
        self.assertAlmostEqual(check["other_cpu_cores_mean"], 0.3)
        self.assertEqual(check["loadavg_1m_max"], 1.3)
        self.assertFalse(check["flagged"])
        busy = [dict(row, host_busy_ticks=row["host_busy_ticks"] * 3) for row in samples]
        self.assertTrue(runner.host_check(busy, ticks_per_second=100, own_user="cyc")["flagged"])
        visitor = [dict(row, users=["cyc", "alice"]) for row in samples]
        check = runner.host_check(visitor, ticks_per_second=100, own_user="cyc")
        self.assertEqual(check["other_users"], ["alice"])
        self.assertTrue(check["flagged"])

    def test_cpuset_parsing(self):
        self.assertEqual(runner.cpuset("4-7"), {4, 5, 6, 7})
        self.assertEqual(runner.cpuset("0,2,8-9"), {0, 2, 8, 9})
        with self.assertRaises(ValueError):
            runner.cpuset("7-4")

    def test_pair_options_reach_runner(self):
        from unittest.mock import patch
        argv = ["runner", ".", ".", ".", "--warm-pairs", "8", "--cold-pairs", "10"]
        with patch("sys.argv", argv), patch.object(runner, "plan", return_value=[]) as plan:
            try:
                runner.main()
            except SystemExit as error:
                self.fail(f"配對參數解析失敗 {error}")
            plan.assert_called_once_with(8, 10)

    def test_smoke_engine_identity(self):
        import hashlib
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from unittest.mock import patch
        self.assertTrue(hasattr(runner, "smoke_engine"))
        with TemporaryDirectory() as tmp, patch.dict("os.environ", {"I46_BUILDER_LEVEL": "3"}):
            root = Path(tmp)
            (root / "engine_n1.engine").symlink_to("actual")
            with self.assertRaises(FileNotFoundError):
                runner.smoke_engine(root, "tensorrt", 1)
            (root / "actual").write_bytes(b"abc")
            info = runner.smoke_engine(root, "tensorrt", 1)
            self.assertEqual(info["sha256"], hashlib.sha256(b"abc").hexdigest())
            self.assertEqual(info["builder_level"], 3)
            self.assertIsNone(runner.smoke_engine(root, "cuda", 1))
            self.assertIn("I46_BUILDER_LEVEL=3", (Path(runner.__file__).parent / "jp7/smoke.sh").read_text())
