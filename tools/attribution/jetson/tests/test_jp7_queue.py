from pathlib import Path
from subprocess import CalledProcessError
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools.attribution.jetson.jp7 import smoke_status

JP7 = Path(smoke_status.__file__).parent


class QueueTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ws = Path(tmp.name)
        self.repo = self.ws / "repo"
        self.v2 = self.ws / "output/i46-v2"
        self.v2.mkdir(parents=True)
        self.revision = "a" * 40
        self.calls = []

    def invoke(self, cmd, **kwargs):
        self.calls.append(Path(cmd[0]).name)
        if self.calls[-1] == "build.sh":
            release = self.ws / "cache/target-round2/release"
            release.mkdir(parents=True, exist_ok=True)
            for name in ("seggpt_rs", "seggpt-http"):
                (release / name).touch(mode=0o755)
            (release / "seggpt_rs.source").write_text(self.revision + "\n")
        elif self.calls[-1] == "smoke.sh":
            dest = Path(cmd[1])
            dest.mkdir(exist_ok=True)
            (dest / "runner.log").write_text("runner exit=0\nmaps exit=0\nSMOKE_DONE\n")

    def prepare(self, invoke=None):
        self.assertTrue((JP7 / "queue_state.py").is_file(), "缺少依版本判定的佇列準備步驟")
        from tools.attribution.jetson.jp7 import queue_state
        with patch.object(queue_state, "head", side_effect=lambda repo: self.revision), \
                patch.object(queue_state.subprocess, "run", side_effect=invoke or self.invoke):
            queue_state.prepare(self.repo, self.ws, self.v2)

    def test_new_revision_rebuilds_and_archives_smoke_only(self):
        matrix = self.v2 / "main/matrix.log"
        matrix.parent.mkdir()
        matrix.write_text("MATRIX_DONE --mode warm\n")
        (self.v2 / "build.done").touch()
        self.prepare()
        first = self.revision
        self.assertEqual((self.v2 / "build.done").read_text().strip(), first)
        self.prepare()
        self.assertEqual(self.calls, ["build.sh", "smoke.sh"])
        self.revision = "b" * 40
        self.prepare()
        self.assertEqual(self.calls, ["build.sh", "smoke.sh"] * 2)
        self.assertEqual((self.v2 / "smoke/commit").read_text().strip(), self.revision)
        archived, = (self.v2 / "smoke-archive").iterdir()
        self.assertRegex(archived.name, r"^\d{8}T\d{6}")
        self.assertEqual((archived / "commit").read_text().strip(), first)
        self.assertIn("SMOKE_DONE", (archived / "runner.log").read_text())
        self.assertEqual(matrix.read_text(), "MATRIX_DONE --mode warm\n")

    def test_missing_or_failed_smoke_is_archived_even_at_same_revision(self):
        self.prepare()
        (self.v2 / "smoke/commit").unlink()
        self.prepare()
        (self.v2 / "smoke/runner.log").write_text("maps exit=0\nSMOKE_DONE\ncell failed\n")
        self.prepare()
        self.assertEqual(self.calls, ["build.sh", "smoke.sh", "smoke.sh", "smoke.sh"])
        self.assertEqual(len(list((self.v2 / "smoke-archive").iterdir())), 2)

    def test_failed_build_and_smoke_cannot_publish_completion(self):
        def fail(cmd, **kwargs):
            raise CalledProcessError(1, cmd)
        with self.assertRaises(CalledProcessError):
            self.prepare(fail)
        self.assertFalse((self.v2 / "build.done").exists())
        def bad_smoke(cmd, **kwargs):
            self.invoke(cmd)
            if self.calls[-1] == "smoke.sh":
                (self.v2 / "smoke/runner.log").write_text("SMOKE_FAILED\n")
        with self.assertRaises(RuntimeError):
            self.prepare(bad_smoke)
        self.assertFalse((self.v2 / "smoke/commit").exists())
        self.prepare()
        self.assertEqual(self.calls, ["build.sh", "smoke.sh", "smoke.sh"])

    def test_revision_change_during_build_stops_queue(self):
        def changed(cmd, **kwargs):
            self.invoke(cmd)
            self.revision = "b" * 40
        with self.assertRaises(RuntimeError):
            self.prepare(changed)
        self.assertFalse((self.v2 / "build.done").exists())
        self.assertEqual(self.calls, ["build.sh"])

    def test_matching_revision_still_requires_successful_runner_and_maps(self):
        for status in ("runner exit=1\nmaps exit=0", "runner exit=0\nmaps exit=0\nSMOKE_FAILED"):
            log = self.v2 / "runner.log"
            log.write_text(status + "\nSMOKE_DONE\n")
            self.assertFalse(smoke_status.complete(log), status)

    def test_missing_binary_invalidates_cached_build(self):
        self.prepare()
        (self.ws / "cache/target-round2/release/seggpt-http").unlink()
        self.prepare()
        self.assertEqual(self.calls, ["build.sh", "smoke.sh"] * 2)

    def test_round2_order_and_independent_resume(self):
        from tools.attribution.jetson.jp7 import queue_state
        self.assertTrue(hasattr(queue_state, "round2"), "缺少第二階段")
        expected = [["a1-m3.sh"], ["a6.sh"], ["m7.sh"], ["m6.sh"],
                    ["m1.sh", "--mode", "fixed-concurrency"], ["m1.sh", "--mode", "fixed-rate"], ["m4.sh"]]
        def run(cmd, **kwargs):
            self.assertEqual(kwargs["env"]["SEGGPT_ROUND2_RESULTS"], str(self.v2 / "round2"))
            self.assertTrue(kwargs["check"])
            self.calls.append([Path(cmd[0]).name, *cmd[1:]])
            if len(self.calls) == 6:
                raise CalledProcessError(1, cmd)
        with patch.object(queue_state.subprocess, "run", side_effect=run):
            with self.assertRaises(CalledProcessError):
                queue_state.round2(self.repo, self.v2)
            self.assertEqual(self.calls, expected[:6])
            queue_state.round2(self.repo, self.v2)
            self.assertEqual(self.calls, expected[:6] + expected[5:])
            queue_state.round2(self.repo, self.v2)
            self.assertEqual(self.calls, expected[:6] + expected[5:])
            marker = self.v2 / "round2/.queue/m1-fixed-rate.done"
            marker.write_text("m1 --mode fixed-concurrency\n")
            queue_state.round2(self.repo, self.v2)
            self.assertEqual(self.calls, expected[:6] + expected[5:] + [expected[5]])

    def test_round2_precedes_queue_done_and_failure_stops_queue(self):
        queue = (JP7 / "queue.sh").read_text()
        self.assertIn('queue_state round2 "$v2" ||', queue)
        self.assertLess(queue.index('run long "'), queue.index('queue_state round2'))
        self.assertLess(queue.index('queue_state round2'), queue.index('log QUEUE_DONE'))
        self.assertIn('exit 1', queue.split('queue_state round2')[1].split('log QUEUE_DONE')[0])

    def test_incomplete_runner_stops_before_round2(self):
        import io
        from tools.attribution.jetson import runner
        for status in ("failed", "missing_model"):
            with patch("sys.argv", ["runner", str(self.v2), "models", "rust"]), \
                    patch("sys.stdout", io.StringIO()), \
                    patch.object(runner, "plan", return_value=[("cuda", 1, "warm", 1, "rust")]), \
                    patch.object(runner, "run_step", return_value=status):
                with self.assertRaises(SystemExit) as failure:
                    runner.main()
                self.assertNotEqual(failure.exception.code, 0)

    def test_failed_matrix_releases_lock_and_never_marks_done(self):
        matrix = (JP7 / "matrix.sh").read_text()
        queue = (JP7 / "queue.sh").read_text()
        self.assertIn('rc=$?', matrix)
        self.assertLess(matrix.index('state "after'), matrix.index('exit "$rc"'))
        self.assertLess(matrix.index('exit "$rc"'), matrix.index('log "MATRIX_DONE'))
        self.assertIn('"${args[@]}" ||', queue)
        self.assertIn("exit 1", queue.split('"${args[@]}" ||')[1].split('log "matrix $name done"')[0])

    def test_b1_matched_workers_and_order(self):
        from tools.attribution.jetson.jp7 import queue_state
        queue = (JP7 / "queue.sh").read_text()
        self.assertIn('run main-ref "cuda:1 cuda:8" "" "${baseline[@]}"', queue)
        self.assertIn('run prewarm "cuda:1 cuda:8" "I35_CPU_PREWARM_MS=50" "${baseline[@]}"', queue)
        self.assertLess(queue.index("run main-ref"), queue.index("run prewarm"))
        self.assertLess(queue.index("run prewarm"), queue.index("run smaps"))
        self.prepare()
        worker = self.ws / "cache/target-round2/release/seggpt_rs"
        with patch.object(queue_state, "head", return_value=self.revision):
            args = (self.repo, self.ws, self.v2, "image", "cuda:1 cuda:8", "--mode warm")
            queue_state.b1(*args, "main-ref", "")
            queue_state.b1(*args, "prewarm", "I35_CPU_PREWARM_MS=50")
            worker.write_bytes(b"changed")
            with self.assertRaises(RuntimeError):
                queue_state.b1(*args, "prewarm", "I35_CPU_PREWARM_MS=50")
            queue_state.b1(*args, "main-ref", "")
            self.assertTrue(list((self.v2 / "b1-archive").iterdir()))

    def test_second_phase_sequence_and_lock(self):
        queue = (JP7 / "queue.sh").read_text()
        self.assertIn("for w in 3 4; do", queue)
        order = ["queue_state prepare", "run main-ref", "run prewarm", "engine_task trtexec-ort-n1",
                 "for builder in ort trtexec", "for trial in 1 2 3", "for w in 3 4", "run smaps",
                 "run long", "queue_state round2", "log QUEUE_DONE"]
        positions = [queue.index(key) for key in order]
        self.assertEqual(positions, sorted(positions))
        self.assertIn('locked 60 "$name"', queue)
        self.assertIn('engine_task "trt-n8-workspace/ws$w" --workspace "$w"', queue)
        self.assertIn("flock 8 || exit 1", queue)

    def test_b1_lock_and_image(self):
        queue = (JP7 / "queue.sh").read_text()
        self.assertIn('SEGGPT_JETSON_IMAGE=$image', queue)
        for name in ("matrix.sh", "smoke.sh"):
            self.assertIn("flock 8 || exit 1", (JP7 / name).read_text())
