from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools.attribution import desktop


class DesktopTest(unittest.TestCase):
    def test_plan_pairs_24_warm_runs_and_72_fresh_cold_runs(self):
        steps = desktop.plan()
        warm = [step for step in steps if step.round == 0]
        cold = [step for step in steps if step.round > 0]
        self.assertEqual((len(warm), len(cold)), (24, 72))
        self.assertEqual({step.n for step in warm}, {1, 2, 4, 8})
        self.assertEqual({step.ep for step in warm}, {"cuda", "cuda-tf32", "tensorrt-context"})
        self.assertNotEqual(cold[0].language, cold[24].language)
        self.assertEqual(len({step.name for step in steps}), 96)

    def test_commands_mount_wsl_and_use_selected_runner_and_context(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for step in (
                desktop.Run("python", "cuda-tf32", 8, 0),
                desktop.Run("rust", "tensorrt-context", 2, 1),
            ):
                command = desktop.command(step, root, root, root, root)
                self.assertIn("/dev/dxg", command)
                self.assertIn("/usr/lib/wsl:/usr/lib/wsl:ro", command)
                self.assertNotIn("--gpus", command)
                self.assertIn(step.name, command)
                self.assertTrue(step.name.startswith("seggpt-i31-desktop-"))
                self.assertIn("seggpt.desktop=i31", command)
                self.assertIn(
                    "seggpt-i31-desktop:python" if step.language == "python"
                    else "seggpt-i31-desktop:cli", command,
                )
                if step.round == 0:
                    self.assertIn("--samples", command)
                    self.assertIn("100", command)
                    self.assertIn("5", command)
                else:
                    self.assertIn("--measure", command)
                    self.assertIn("NVIDIA_TF32_OVERRIDE=0", command)
                    self.assertIn("/contexts", command)

    def test_memory_gate_blocks_below_six_gib_and_reads_memavailable(self):
        self.assertEqual(desktop.available_kib("MemFree: 99 kB\nMemAvailable: 6460000 kB\n"),
                         6460000)
        with self.assertRaisesRegex(RuntimeError, "6 GiB"):
            desktop.require_memory(6 * 1024**2 - 1)

    def test_prebuild_invokes_the_external_engine_exporter(self):
        root = Path("/work")
        command = desktop.prebuild_command(8, root, root, root)
        self.assertIn("--entrypoint", command)
        self.assertEqual(command[command.index("--entrypoint") + 1], "python3")
        self.assertIn("tools.attribution.prebuild_context", command)
        self.assertIn("seggpt-i31-desktop:python", command)
        self.assertIn("seggpt.desktop=i31", command)
        self.assertIn("seggpt-i31-desktop-prebuild-n8", command)
        self.assertEqual(command[-3:], ["/models", "/contexts", "8"])

    def test_gpu_monitor_records_raw_samples_and_stops_after_failure(self):
        self.assertTrue(callable(getattr(desktop, "monitor_gpu", None)))
        with tempfile.TemporaryDirectory() as temp:
            destination = Path(temp)
            with patch.object(desktop.subprocess, "Popen") as popen:
                def start(command, *, stdout, stderr):
                    self.assertIn("--loop-ms=500", command)
                    fields = next(arg for arg in command if arg.startswith("--query-gpu="))
                    for field in ("timestamp", "power.draw", "temperature.gpu", "clocks.sm"):
                        self.assertIn(field, fields)
                    stdout.write("2026/12/07 23:00:00.000, 36.87, 44, 967\n")
                    return popen.return_value

                popen.side_effect = start
                popen.return_value.__enter__.return_value = popen.return_value
                popen.return_value.poll.return_value = None
                with self.assertRaisesRegex(ValueError, "推論失敗"):
                    with desktop.monitor_gpu(destination):
                        raise ValueError("推論失敗")
                popen.return_value.terminate.assert_called_once()
                self.assertIn("36.87, 44, 967", (destination / "gpu-samples.csv").read_text())
