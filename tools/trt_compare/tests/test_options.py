import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class OptionsTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.raw = Path(temporary.name)

    def log(self, cell, *lines):
        directory = self.raw / cell
        directory.mkdir()
        (directory / "trtexec.log").write_text("".join(
            f"100.000\t[01/01/2027-00:00:00] [I] {line}\n" for line in lines))

    def cli(self):
        return subprocess.run([sys.executable, "-B", "-m", "tools.trt_compare.options",
                               str(self.raw)], capture_output=True, text=True)

    def report(self):
        result = self.cli()
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_sections_empty_values_and_skipped_inference(self):
        for version in ("trt10", "trt11"):
            self.log(f"build-n1-r1-{version}", "=== Model Options ===", "Format: ONNX",
                     "=== Build Options ===", "Format: fp32:CHW", "Skip inference: Enabled",
                     "Calibration:" if version == "trt10" else "Green Context:Disabled",
                     "=== System Options ===", "Device: 0", "=== Inference Options ===",
                     "Spin-wait: " + ("Disabled" if version == "trt10" else "Enabled"),
                     "=== Reporting Options ===", "Verbose: Disabled",
                     "=== Device Information ===", "SMs: 16")
        group = self.report()["build"]
        self.assertEqual(group["inactive_sections"], ["Inference Options"])
        self.assertEqual(set(group["same"]), {"Model Options / Format", "Build Options / Format",
                         "Build Options / Skip inference", "System Options / Device",
                         "Reporting Options / Verbose"})
        self.assertEqual(group["same"]["Build Options / Format"][0]["value"], "fp32:CHW")
        self.assertEqual(group["only"]["Build Options / Calibration"],
                         [{"cells": ["n1-r1"], "trt10": ""}])
        self.assertEqual(group["only"]["Build Options / Green Context"][0]["trt11"], "Disabled")
        self.assertIn("Inference Options / Spin-wait", group["different"])

    def test_groups_each_option_across_pairs_and_locates_drift(self):
        self.log("latency-n8-r1-trt10", "unpaired")
        for cell in ("n1-r1", "n2-r1", "n2-r2"):
            for version in ("trt10", "trt11"):
                value = "on" if (cell, version) == ("n2-r2", "trt11") else "off"
                self.log(f"latency-{cell}-{version}", "=== Inference Options ===",
                         f"Graph: {value}", f"Mode: {version}")
        group = self.report()["latency"]
        self.assertEqual(group["inactive_sections"], [])
        self.assertEqual(group["different"]["Inference Options / Mode"], [
            {"cells": ["n1-r1", "n2-r1", "n2-r2"], "trt10": "trt10", "trt11": "trt11"}])
        self.assertEqual(group["different"]["Inference Options / Graph"], [
            {"cells": ["n2-r2"], "trt10": "off", "trt11": "on"}])

    def test_missing_options_identifies_bad_log(self):
        self.log("build-n1-r1-trt10", "=== Model Options ===", "Format: ONNX")
        self.log("build-n1-r1-trt11", "=== Device Information ===", "SMs: 16")
        result = self.cli()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("build-n1-r1-trt11", result.stderr)
