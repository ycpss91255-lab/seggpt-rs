from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools.attribution import desktop


class QueueTest(unittest.TestCase):
    def test_stages_are_executable_and_include_diagnostic_once(self):
        stages = Path(desktop.__file__).parent / "stages"
        for key in ("a1-m3", "a1-diagnostic", "a6", "a2", "m7", "m6", "m1", "m4"):
            path = stages / (key + ".sh")
            self.assertTrue(path.is_file(), key)
            self.assertTrue(path.stat().st_mode & 0o111, key)
        self.assertNotIn("diagnostic", (stages/"a6.sh").read_text())
        self.assertIn("round2_trt_diagnostic", (stages/"a1-diagnostic.sh").read_text())

    def test_unready_stage_is_not_success(self):
        self.assertTrue(Path(desktop.__file__).with_name("round2_queue.py").exists())
        from tools.attribution import round2_queue as q
        with TemporaryDirectory() as tmp, patch.object(q, "preflight"), patch.object(q, "run_stage") as run:
            root = Path(tmp)
            (root/"queue.exit").write_text("0")
            (root/"a6.exit").write_text("0")
            self.assertEqual(q.queue(root), 75)
            self.assertEqual([c.args[0] for c in run.call_args_list], ["a1-m3", "a1-diagnostic"])
            self.assertEqual((root/"queue.state").read_text().strip(), "blocked a6")
            self.assertEqual((root/"queue.exit").read_text().strip(), "75")
            self.assertFalse((root/"a6.exit").exists())

    def test_missing_executable_blocks_before_any_work(self):
        self.assertTrue(Path(desktop.__file__).with_name("round2_queue.py").exists())
        from tools.attribution import round2_queue as q
        with TemporaryDirectory() as tmp, patch.object(q, "STAGES", Path(tmp)), patch.object(q, "run_stage") as run:
            root = Path(tmp)
            (root/"a1-m3.sh").touch()
            self.assertEqual(q.queue(root), 75)
            run.assert_not_called()
            self.assertEqual((root/"queue.state").read_text().strip(), "blocked a1-m3")

    def test_p1_closed_window_never_starts_docker(self):
        import sys
        from datetime import datetime
        from tools.attribution import round2_segments, round2_trt_diagnostic
        with TemporaryDirectory() as tmp, patch.object(desktop, "LOCK", Path(tmp)/"lock"), \
                patch.object(desktop, "sleep", side_effect=InterruptedError), \
                patch.object(desktop.subprocess, "Popen") as launch:
            flags = ["--" + key + "=" + tmp for key in ("data", "models", "contexts", "output")]
            flags += ["--rust-binary", __file__]
            for date in ("2026-12-31T02:59", "2026-12-31T21:58", "2027-01-01T03:00"):
                now = datetime.fromisoformat(date).replace(tzinfo=desktop.TAIPEI)
                for runner in (round2_segments, round2_trt_diagnostic):
                    run = ["--run"] if runner is round2_segments else []
                    with patch.object(sys, "argv", ["test", *flags, *run]), \
                            patch.object(desktop, "clock", return_value=now), self.assertRaises(InterruptedError):
                        runner.main()
                    launch.assert_not_called()
