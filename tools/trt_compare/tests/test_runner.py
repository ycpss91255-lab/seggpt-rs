import fcntl
import json
import os
from pathlib import Path
import tempfile
import time
import unittest

from tools.trt_compare import runner


FAKE_DOCKER = """#!/usr/bin/env python3
import json, pathlib, sys
argv = sys.argv[1:]
here = pathlib.Path(__file__).parent
if argv[0] == "image":
    print("sha256:" + argv[-1])
    sys.exit()
with open(here / "calls.jsonl", "a") as calls:
    calls.write(json.dumps({"argv": argv, "owner": (here / "measure.owner").read_text()}) + "\\n")
print("Engine built in 1.5 sec.")
if (here / "save-engine").exists():
    saved = next(arg.split("/engine/")[1] for arg in argv if arg.startswith("--saveEngine="))
    (here / "engine" / saved).write_bytes(b"new engine")
if any("seggpt_n8" in arg for arg in argv):
    print("Could not find any implementation for node Conv", file=sys.stderr)
    sys.exit(1)
"""


class RunnerTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        docker = self.root / "docker"
        docker.write_text(FAKE_DOCKER)
        docker.chmod(0o755)
        self.config = runner.Config(
            onnx=self.root / "onnx", engine=self.root / "engine", raw=self.root / "raw",
            lock=self.root / "measure.lock", owner=self.root / "measure.owner",
            docker=str(docker), settle_seconds=0.1, yield_seconds=0.1,
            telemetry=["sh", "-c", "while echo RAM 1/2MB; do sleep 0.05; done"])
        for path in (self.config.onnx, self.config.engine):
            path.mkdir()

    def calls(self):
        path = self.root / "calls.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text().splitlines()]

    def result(self, name):
        return json.loads((self.config.raw / name / "result.json").read_text())

    def test_round_keeps_failed_build_log_and_continues(self):
        runner.run_round(self.config, [("build", 8, 1, "trt10"), ("build", 1, 1, "trt11")], 60)
        failed = self.result("build-n8-r1-trt10")
        self.assertEqual((failed["status"], failed["exit_code"]), ("failed", 1))
        log = (self.config.raw / "build-n8-r1-trt10" / "trtexec.log").read_text()
        self.assertRegex(log, r"(?m)^\d+\.\d+\tCould not find any implementation for node Conv$")
        self.assertEqual(self.result("build-n1-r1-trt11")["status"], "complete")

    def test_each_cell_records_environment_and_telemetry(self):
        runner.run_round(self.config, [("build", 1, 1, "trt10")], 60)
        result = self.result("build-n1-r1-trt10")
        self.assertLess(result["started"], result["finished"])
        for moment in ("before", "after"):
            self.assertLessEqual({"nvpmodel", "governors", "load", "meminfo_kib"},
                                 set(result[moment]))
        path = self.config.raw / "build-n1-r1-trt10" / "signals.jsonl"
        samples = [json.loads(line) for line in path.read_text().splitlines()]
        self.assertTrue(samples)
        self.assertLessEqual({"time", "tegrastats", "gpu_hz", "cooling", "mem_available_kib"},
                             set(samples[0]))

    def test_local_image_is_identified_by_its_content(self):
        runner.run_round(self.config, [("build", 1, 1, "trt10")], 60)
        result = self.result("build-n1-r1-trt10")
        self.assertEqual(result["image_id"], "sha256:" + result["image"])

    def test_completed_cell_is_not_repeated(self):
        for _ in range(2):
            runner.run_round(self.config, [("build", 1, 1, "trt10")], 60)
        self.assertEqual(len(self.calls()), 1)

    def test_owner_names_the_issue_while_running_and_is_removed_afterwards(self):
        runner.run_round(self.config, [("build", 1, 1, "trt10")], 60)
        self.assertEqual(len(self.calls()), 1)
        self.assertRegex(self.calls()[0]["owner"], r"issue=47 start=\S+ expected_end=\S+")
        self.assertFalse(self.config.owner.exists())

    def test_round_waits_for_the_shared_lock(self):
        with self.config.lock.open("a") as other:
            fcntl.flock(other, fcntl.LOCK_EX)
            self.config.owner.write_text("issue=46")
            pid = os.fork()
            if not pid:
                try:
                    runner.run_round(self.config, [("build", 1, 1, "trt10")], 60)
                finally:
                    os._exit(0)
            time.sleep(0.4)
            self.assertEqual(self.calls(), [])
            self.assertEqual(self.config.owner.read_text(), "issue=46")
            fcntl.flock(other, fcntl.LOCK_UN)
        os.waitpid(pid, 0)
        self.assertEqual(len(self.calls()), 1)

    def test_waiting_user_gets_the_lock_between_rounds(self):
        ready, finish = self.root / "ready", self.root / "finish"
        pid = os.fork()
        if not pid:
            try:
                while not self.config.owner.exists():
                    time.sleep(0.005)
                with self.config.lock.open("a") as other:
                    fcntl.flock(other, fcntl.LOCK_EX)
                    ready.write_text(str(len(self.calls())))
                    time.sleep(0.2)
                    finish.write_text(str(len(self.calls())))
            finally:
                os._exit(0)
        groups = [[("build", 1, repeat, "trt10")] for repeat in (1, 2, 3)]
        runner.run_all(self.config, groups, 60)
        os.waitpid(pid, 0)
        self.assertEqual((ready.read_text(), finish.read_text()), ("1", "1"))
        self.assertEqual(len(self.calls()), 3)

    def test_engine_size_is_recorded_only_for_an_engine_this_cell_built(self):
        for name in ("trt10-n1.plan", "trt10-n8.plan"):
            (self.config.engine / name).write_bytes(b"old")
            os.utime(self.config.engine / name, (1, 1))
        steps = {"failed": ("build", 8, 1, "trt10"), "limited": ("limited", 1, 1, "trt10"),
                 "latency": ("latency", 1, 1, "trt10"), "stale": ("build", 1, 1, "trt10")}
        runner.run_round(self.config, list(steps.values()), 60)
        (self.root / "save-engine").touch()
        built = [("build", 1, 2, "trt10"), ("tf32build", 1, 1, "trt10")]
        runner.run_round(self.config, built, 60)
        sizes = {name: self.result("{}-n{}-r{}-{}".format(*step))["engine_bytes"]
                 for name, step in steps.items()}
        self.assertEqual(sizes, dict.fromkeys(steps))
        self.assertEqual([self.result("{}-n{}-r{}-{}".format(*step))["engine_bytes"]
                          for step in built], [10, 10])


if __name__ == "__main__":
    unittest.main()
