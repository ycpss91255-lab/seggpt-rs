import fcntl
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from tools.attribution import desktop as d


def local(value):
    return datetime.fromisoformat(value + "+08:00")


class WindowTest(unittest.TestCase):
    def test_boundaries_holiday_and_weekend(self):
        self.assertTrue(hasattr(d, "next_start"))
        for value, expected in [
            ("2026-12-31T02:59", "2026-12-31T03:00"),
            ("2026-12-31T03:00", "2026-12-31T03:00"),
            ("2026-12-31T21:40", "2027-01-04T03:00"),
            ("2026-12-31T21:50", "2027-01-04T03:00"),
            ("2026-12-31T22:00", "2027-01-04T03:00"),
            ("2027-01-01T04:00", "2027-01-04T03:00"),
            ("2027-01-02T04:00", "2027-01-04T03:00"),
            ("2027-01-03T04:00", "2027-01-04T03:00"),
        ]:
            self.assertEqual(d.next_start(local(value), 1200), local(expected))
        self.assertEqual(d.next_start(datetime.fromisoformat("2026-12-30T19:00+00:00"), 100),
                         local("2026-12-31T03:00"))
        self.assertIsNone(d.next_start(local("2027-01-30T03:00"), 60))
        with self.assertRaises(ValueError):
            d.next_start(datetime(2026, 12, 31), 60)

    def test_lock_released_during_sleep_and_gate_rechecked(self):
        self.assertTrue(hasattr(d, "run_cell"))
        now = local("2026-12-31T02:59")
        calls = []

        def wait(seconds):
            nonlocal now
            with d.LOCK.open("a") as other:
                fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
            now += timedelta(seconds=seconds)

        def gate(*args, **kwargs):
            nonlocal now
            calls.append(now)
            if len(calls) == 1:
                now = local("2026-12-31T21:59")

        def work():
            with d.LOCK.open("a") as other, self.assertRaises(BlockingIOError):
                fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return now

        with tempfile.TemporaryDirectory() as tmp, patch.object(d, "LOCK", Path(tmp)/"lock"), \
                patch.object(d, "clock", side_effect=lambda: now), patch.object(d, "sleep", wait), \
                patch.object(d, "wait_for_host", gate), patch.object(d.subprocess, "Popen") as popen:
            self.assertEqual(d.run_cell(238, work), local("2027-01-04T03:00"))
            self.assertEqual(len(calls), 2)
            popen.assert_not_called()

    def test_inherited_lock_is_free_even_before_first_window(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(d, "LOCK", Path(tmp)/"lock"), \
                d.LOCK.open("a") as owner, patch.dict(d.os.environ, {"SEGGPT_I31_LOCK_FD": str(owner.fileno())}), \
                patch.object(d, "clock", return_value=local("2026-12-31T02:59")), \
                patch.object(d, "sleep", side_effect=InterruptedError):
            fcntl.flock(owner, fcntl.LOCK_EX)
            with self.assertRaises(InterruptedError):
                d.run_cell(238, self.fail)
            with d.LOCK.open("a") as other:
                self.assertIsNone(fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB))

    def test_overrun_only_after_close_with_five_minute_limit(self):
        self.assertTrue(hasattr(d, "overrun"))
        day = local("2026-12-31T21:58")
        for value, remaining, expected in [
            ("2026-12-31T21:59", 400, False), ("2026-12-31T22:00", 300, False),
            ("2026-12-31T22:00", 301, True), ("2026-12-31T22:05", 0, True),
            ("2027-01-04T03:00", 0, True),
        ]:
            self.assertEqual(d.overrun(day, local(value), remaining), expected)

    def test_stop_only_owned_id_name_and_both_labels(self):
        self.assertTrue(hasattr(d, "stop_owned"))
        import json
        with tempfile.TemporaryDirectory() as tmp, patch.object(d.subprocess, "run") as run:
            cid = Path(tmp)/"cid"
            cid.write_text("a"*64)
            info = {"Name": "/job", "Id": "a"*64, "Config": {"Labels": {
                "seggpt.local": "i31", "seggpt.run": "token"}}}
            for name, token in [("other", "token"), ("job", "other")]:
                run.return_value.returncode = 0
                run.return_value.stdout = json.dumps([info])
                with self.assertRaises(RuntimeError):
                    d.stop_owned(cid, name, token)
                self.assertEqual(run.call_args.args[0][1], "inspect")
            d.stop_owned(cid, "job", "token")
            self.assertEqual(run.call_args.args[0][-1], "a"*64)
            self.assertEqual(run.call_args.args[0][1], "stop")

    def test_window_expiry_archives_whole_cell(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = [Path(tmp)/key for key in ("python", "rust")]
            for path in paths:
                path.mkdir()
            with patch.object(d, "clock", side_effect=[local("2026-12-31T21:55")]*2 +
                              [local("2026-12-31T22:05")]), self.assertRaises(d.WindowClosed):
                with d.watched(d.container("test"), seconds=90) as (command, _):
                    self.assertIn("--cidfile", command)
            d.archive_cell(paths, "timeout")
            attempt, = (Path(tmp)/"attempts").iterdir()
            self.assertEqual({p.name for p in attempt.iterdir()}, {"retry.json", "python", "rust"})
