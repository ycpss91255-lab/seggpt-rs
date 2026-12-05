import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import deployment


class DeploymentTest(unittest.TestCase):
    def test_production_defaults_use_original_sampling_boundary(self):
        with TemporaryDirectory() as folder:
            checkout = Path(folder) / "checkout"
            cases = Path(folder) / "data/testset/cases.json"
            cases.parent.mkdir(parents=True)
            cases.write_text(json.dumps([{
                "id": "bike-packing-n1", "target": "target.png",
                "refs": [{"image": "ref.png", "mask": "mask.png"}],
            }]))
            with (
                patch.object(sys, "argv", ["deployment", "--samples", "1"]),
                patch.object(deployment, "CHECKOUT", checkout),
                patch.object(deployment, "output", side_effect=[folder, *2 * ['[{"Id":"sha256:test","Size":1024}]']]),
                patch.object(deployment, "check_gpu", return_value="空閒"),
                patch.object(deployment, "run", return_value={"idle_rss_bytes": 1024}) as run,
            ):
                deployment.main()

            self.assertEqual([call.args[2] for call in run.call_args_list], [
                "rust-cuda", "rust-tensorrt-prebuilt",
            ])
            for call in run.call_args_list:
                self.assertNotIn("snapshot_rss", call.kwargs)
                self.assertFalse(any("SEGGPT_MEMORY_EXPERIMENT" in item for item in call.args[4]))
            cuda, trt = [call.args[4] for call in run.call_args_list]
            self.assertEqual(cuda[:3], (
                "seggpt-i54-runtime:local", "--measure", "/ws/output/i39/models",
            ))
            self.assertEqual(trt[:6], (
                "-e", "NVIDIA_TF32_OVERRIDE=0", "seggpt-i54-runtime-prebuilt:local",
                "--measure", "--tensorrt-context", "/ws/.cache/i54/runtime-context",
            ))
            for command in (cuda, trt):
                self.assertNotIn("--entrypoint", command)
                self.assertIn("/ws/data/testset/target.png", command)
                self.assertEqual(command[-2:], ("/ws/data/testset/ref.png", "/ws/data/testset/mask.png"))
            report = Path(folder) / "output/i54/official-runtime/runtime.json"
            self.assertEqual(len(json.loads(report.read_text())), 2)
