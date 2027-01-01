import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools.attribution.jetson import runner


class EngineTest(unittest.TestCase):
    def setUp(self):
        self.assertTrue((Path(runner.__file__).parent / "jp7/engine_profile.py").exists())
        from tools.attribution.jetson.jp7 import engine_profile
        self.engine = engine_profile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_window_excludes_load_and_profile(self):
        lines = [(0, "Load engine"), (4, "[I] Starting inference"),
                 (11, "[I] Timing trace has 10 queries over 6.2 s"),
                 (12, "[I] GPU Compute Time: min = 580 ms, median = 601.2 ms, percentile(90%) = 650 ms"),
                 (13, "[I] Starting inference")]
        samples = [(t, 100, 200) for t in range(16)]
        data = self.engine.parse(lines, samples)
        self.assertEqual(data["iterations"], 10)
        self.assertEqual(data["gpu_compute_median_ms"], 601.2)
        self.assertEqual([row[0] for row in data["clocks"]], list(range(5, 11)))
        for bad in (lines[2:], lines[:3], lines[:1]):
            with self.assertRaises(ValueError):
                self.engine.parse(bad, samples)
        with self.assertRaises(ValueError):
            self.engine.parse(lines, samples[:4])

    def test_actual_engine_resume_and_hash(self):
        source = self.root / "actual.engine"
        source.write_bytes(b"one")
        link = self.root / "engine_n1.engine"
        link.symlink_to(source)
        out = self.root / "profile"
        def measure(cmd, log):
            self.assertIn("--loadEngine=" + str(source), cmd)
            self.assertIn("--dumpProfile", cmd)
            self.assertIn("--separateProfileRun", cmd)
            log.write_text("ok")
            (out / "profile.json").write_text('[{"name":"layer"}]')
            return dict(iterations=10, gpu_compute_median_ms=601, clocks=[[1, 2, 3]])
        with patch.object(self.engine, "measure", side_effect=measure) as run:
            for _ in range(2):
                self.engine.cached(link, out)
            run.assert_called_once()
            source.write_bytes(b"two")
            self.engine.cached(link, out)
            self.assertEqual(run.call_count, 2)
        self.assertEqual(json.loads((out / "result.json").read_text())["sha256"], runner.sha256(source))
        self.assertTrue(link.is_symlink())

    def test_build_isolation_cleanup_and_resume(self):
        self.assertTrue(hasattr(self.engine, "build_trial"))
        model = self.root / "model.onnx"
        model.write_bytes(b"model")
        dirs = set()
        def build(cmd, **kwargs):
            kwargs["stdout"].write("build")
            if "--noTF32" in cmd:
                self.assertIn("--skipInference", cmd)
                self.assertIn("--memPoolSize=workspace:2048M", cmd)
                target = Path(next(arg.split("=", 1)[1] for arg in cmd if arg.startswith("--saveEngine=")))
            else:
                self.assertIn("--workspace-gib", cmd)
                self.assertIn("--builder-level", cmd)
                target = Path(cmd[cmd.index("1") + 1]) / "ort.engine"
                target.parent.mkdir(exist_ok=True)
            dirs.add(target.parent)
            target.write_bytes(b"engine")
        def measure(cmd, log):
            log.write_text("timing")
            (log.parent / "profile.json").write_text("[{}]")
            return dict(iterations=10, gpu_compute_median_ms=600, clocks=[[1, 2, 3]])
        with patch.object(self.engine.subprocess, "run", side_effect=build) as run, \
                patch.object(self.engine, "measure", side_effect=measure):
            for method in ("ort", "trtexec"):
                for i in range(3):
                    out = self.root / method / str(i)
                    for _ in range(2):
                        self.engine.build_trial(model, out, method)
                    self.assertGreaterEqual(json.loads((out / "result.json").read_text())["build_seconds"], 0)
            self.assertEqual(run.call_count, 6)
            self.assertEqual(len(dirs), 6)
            with patch.object(self.engine, "measure", side_effect=ValueError):
                with self.assertRaises(ValueError):
                    self.engine.build_trial(model, self.root / "failed", "ort")
            self.assertFalse((self.root / "failed/result.json").exists())
            self.assertFalse(list(self.root.rglob("*.engine")))

    def test_workspace_failure_and_resume(self):
        self.assertTrue(hasattr(self.engine, "workspace_trial"))
        model = self.root / "model"
        model.write_bytes(b"onnx")
        out = self.root / "ws3"
        def run(cmd, **kwargs):
            self.assertEqual(cmd[-2:], ["--workspace-gib", "3"])
            kwargs["stdout"].write("verbose")
            (Path(cmd[cmd.index("8") + 1]) / "n8.engine").write_bytes(b"built")
        with patch.object(self.engine.subprocess, "run", side_effect=run) as build:
            self.engine.workspace_trial(model, out, 3)
            self.engine.workspace_trial(model, out, 3)
            build.assert_called_once()
            (out / "exit").write_text("1")
            build.side_effect = self.engine.subprocess.CalledProcessError(2, "context")
            with self.assertRaises(self.engine.subprocess.CalledProcessError):
                self.engine.workspace_trial(model, out, 3)
            self.assertEqual((out / "exit").read_text().strip(), "2")
            self.assertFalse(list(out.rglob("*.engine")))

    def test_incomplete_trial_must_not_skip(self):
        out = self.root
        (out / "timing.log").write_text("run")
        (out / "profile.json").write_text("[{}]")
        spec = ["ort", "a" * 64, 3, 2, *self.engine.TIMING]
        result = dict(signature=spec, sha256="a" * 64, clocks=[[1, 2, 3]], iterations=10,
                      gpu_compute_median_ms=600)
        (out / "result.json").write_text(json.dumps(result))
        self.assertFalse(self.engine.complete(out, spec))
