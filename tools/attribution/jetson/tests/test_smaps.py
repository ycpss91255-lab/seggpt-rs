from pathlib import Path
from tempfile import TemporaryDirectory
import unittest


def mapping(name, rss, anon):
    return (f"1000-2000 rw-p 00000000 00:00 0 {name}\n"
            f"Rss: {rss} kB\nAnonymous: {anon} kB\n")


class SmapsTest(unittest.TestCase):
    def test_anonymous_cow_shmem_and_gpu_are_not_double_counted(self):
        self.assertTrue(Path(__file__).parents[1].joinpath("smaps.py").exists())
        from tools.attribution.jetson.smaps import breakdown
        data = (mapping("[heap]", 20, 20) + mapping("/a/libcuda.so.1", 18, 3)
                + mapping("/a/libcuda.so.1", 2, 0) + mapping("/dev/nvhost-gpu", 0, 0)
                + mapping("/dev/shm/shared", 4, 0) + mapping("/models/a.engine", 21, 1))
        row = breakdown("Rss: 66 kB\nAnonymous: 24 kB\n", data, limit=1)
        self.assertEqual(row["rss_kib"], 66)
        self.assertEqual(row["mapped_rss_kib"], 65)
        self.assertEqual(row["anonymous_kib"], 24)
        self.assertEqual(row["file_kib"], 37)
        self.assertEqual(row["other_kib"], 4)
        self.assertEqual(row["top_files_kib"], {"/models/a.engine": 20})
        self.assertEqual(row["gpu_mappings_kib"], {"/a/libcuda.so.1": 17, "/dev/nvhost-gpu": 0})
        self.assertEqual(row["gpu_kib"], 17)

    def test_snapshot_uses_worker_pid_and_rejects_missing_fields(self):
        self.assertTrue(Path(__file__).parents[1].joinpath("smaps.py").exists())
        from tools.attribution.jetson.smaps import snapshot
        with TemporaryDirectory() as tmp:
            proc = Path(tmp) / "42"
            proc.mkdir()
            (proc / "smaps_rollup").write_text("Rss: 5 kB\nAnonymous: 3 kB\n")
            (proc / "smaps").write_text(mapping("/lib/test.so", 5, 3))
            self.assertEqual(snapshot(42, Path(tmp))["file_kib"], 2)
            with self.assertRaises(FileNotFoundError):
                snapshot(43, Path(tmp))
            for malformed in ["", mapping("", 2, 5), mapping("", 3, 0).split("Anonymous")[0]]:
                (proc / "smaps").write_text(malformed)
                with self.assertRaises(ValueError):
                    snapshot(42, Path(tmp))

    def test_peak_tracks_highest_observed_snapshot_not_last(self):
        from unittest.mock import patch
        from tools.attribution.jetson import smaps
        self.assertTrue(hasattr(smaps, "Sampler"))
        sampler = smaps.Sampler(42)
        with patch.object(smaps, "rss_kib", side_effect=[20, 40, 30, 45]), \
                patch.object(smaps, "snapshot", side_effect=[{"rss_kib": 20}, {"rss_kib": 40},
                                                            {"rss_kib": 35}]) as read:
            for _ in range(4):
                sampler.sample()
            self.assertEqual(sampler.peak["rss_kib"], 40)
            self.assertEqual(read.call_count, 3)
            read.assert_called_with(42)

    def test_handshake_captures_idle_and_peak_or_fails_closed(self):
        import io
        from unittest.mock import patch
        from tools.attribution.jetson import smaps
        self.assertTrue(hasattr(smaps, "Sampler"))
        for failure in (None, PermissionError, ProcessLookupError):
            sampler = smaps.Sampler(42)
            pipe = io.StringIO()
            with patch.object(smaps, "snapshot", return_value={"rss_kib": 11}), \
                    patch.object(smaps, "rss_kib", return_value=11, side_effect=failure):
                sampler.handle({"event": "ready", "pid": 42}, pipe)
                self.assertEqual(pipe.getvalue(), "RUN\n")
                sampler.handle({"event": "done"}, pipe)
                self.assertEqual(pipe.getvalue(), "RUN\nEXIT\n")
                sampler.close()
                if failure:
                    self.assertIn("error", sampler.result())
                else:
                    for phase in ("idle", "peak"):
                        self.assertEqual(sampler.result()[phase]["rss_kib"], 11)

    def test_worker_barrier_is_opt_in_and_rejects_eof(self):
        import io
        from unittest.mock import patch
        from tools.attribution.jetson import worker
        self.assertTrue(hasattr(worker, "smaps_wait"))
        with patch.dict("os.environ", {}, clear=True), patch("sys.stdin", io.StringIO("RUN\nEXIT\n")):
            worker.smaps_wait("EXIT")
            with patch.dict("os.environ", {"I46_SMAPS": "1"}):
                worker.smaps_wait("RUN")
                worker.smaps_wait("EXIT")
                with self.assertRaises(ValueError):
                    worker.smaps_wait("EXIT")

    def test_smaps_workers_wait_after_ready_and_done(self):
        root = Path(__file__).parents[1]
        for filename in ("worker.py", "rust_worker.rs"):
            text = (root / filename).read_text()
            for event, token in (("ready", "RUN"), ("done", "EXIT")):
                self.assertIn(f'smaps_wait("{token}")', text.split(f'"{event}"')[-1])

    def test_queue_runs_separate_smaps_matrix(self):
        root = Path(__file__).parents[1]
        import shlex
        from tools.attribution.jetson import runner
        queue = (root / "jp7/queue.sh").read_text()
        args = shlex.split(next(line for line in queue.splitlines() if line.startswith("run smaps ")))[4:]
        self.assertEqual(args, ["--smaps", "--mode", "warm", "--warm-pairs", "2"])
        self.assertIn('local args=("$@")', queue)
        self.assertIn('MATRIX_DONE ${args[*]}', queue)
        self.assertIn('--mode cold', (root / "jp7/matrix.sh").read_text())
        steps = runner.select(runner.plan(int(args[-1]), 6), modes={args[2]})
        self.assertEqual(len(steps), 32)
        self.assertEqual([s[-1] for s in steps], ["python", "rust", "rust", "python"] * 8)
        self.assertIn('diagnostic.add_argument("--smaps"', (root / "runner.py").read_text())

    def test_runner_reads_live_worker_proc_for_both_languages(self):
        import json
        import subprocess
        import sys
        from unittest.mock import patch
        from tools.attribution.jetson import runner

        program = """import json, os, signal, sys
signal.alarm(10)
assert os.environ["I46_SMAPS"] == "1"
def event(name):
    print("I35 " + json.dumps(dict(event=name, pid=os.getpid())), flush=True)
event("ready")
assert input() == "RUN"
event("begin")
buffer = bytearray(3 * 1024 * 1024)
event("sample")
event("done")
assert input() == "EXIT"
"""
        popen = subprocess.Popen
        def fake_worker(command, **kwargs):
            return popen([sys.executable, "-c", program], **kwargs)

        with TemporaryDirectory() as tmp, patch.object(runner, "telemetry"), \
                patch.object(runner, "host_check", return_value={"flagged": False}), \
                patch.object(runner.subprocess, "Popen", side_effect=fake_worker):
            for language in ("python", "rust"):
                dest = Path(tmp) / language
                step = ("cuda", 1, "cold", 1, language)
                status = runner.execute(step, dest, Path(__file__), "unused", smaps=True)
                self.assertEqual(status, "complete", (dest / "stderr.log").read_text())
                data = json.loads((dest / "result.json").read_text())
                for stage in ("idle", "peak"):
                    snap = data["smaps"][stage]
                    self.assertEqual(snap["pid"], data["events"][0]["pid"])
                    self.assertGreater(snap["rss_kib"], 0)
