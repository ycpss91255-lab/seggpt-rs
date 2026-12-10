from pathlib import Path
import json
import sys
import tempfile
import unittest
from unittest.mock import patch

from tools.attribution import desktop


class DesktopTest(unittest.TestCase):
    def test_warm_worker_markers_record_host_window(self):
        self.assertTrue(callable(getattr(desktop, "measure_warm", None)))
        program = (
            "print('執行案例', flush=True); print('I31_INFERENCE_BEGIN', flush=True); "
            "__import__('time').sleep(.03); print('I31_INFERENCE_END', flush=True)"
        )
        with tempfile.TemporaryFile(mode="w+") as log:
            window = desktop.measure_warm([sys.executable, "-u", "-c", program],
                                          log, count=100, timeout=5)
            self.assertEqual(window["inferences"], 100)
            self.assertEqual(window["gpu_timestamp_offset_minutes"], 0)
            self.assertGreater(window["end_unix_seconds"], window["start_unix_seconds"])
            log.seek(0)
            self.assertIn("執行案例", log.read())

    def test_timestamped_resume_archives_old_completed_runs(self):
        with tempfile.TemporaryDirectory() as temp:
            destination = Path(temp) / "warm"
            destination.mkdir()
            result = {"warmup": 5, "statistics": {key: {"samples_ms": [1] * 100}
                                                  for key in ("session_ms", "end_to_end_ms")}}
            (destination / "result.json").write_text(json.dumps(result))
            self.assertTrue(desktop.resume_destination(destination, require_window=True))
            self.assertEqual(len(list((Path(temp) / "attempts").glob("*/warm/result.json"))), 1)
            destination.mkdir()
            result["inference_window"] = {
                "start_unix_seconds": 100, "end_unix_seconds": 200, "inferences": 100,
                "gpu_timestamp_offset_minutes": 0,
            }
            (destination / "result.json").write_text(json.dumps(result))
            self.assertFalse(desktop.resume_destination(destination, require_window=True))

    def test_timed_command_uses_original_images_with_readonly_worker_mounts(self):
        path = Path("/work")
        for language, mount in (
            ("python", "/app/tools/attribution/inference.py:ro"),
            ("rust", "/usr/local/bin/seggpt_rs:ro"),
        ):
            step = desktop.Run(language, "cuda", 1, 0)
            args = desktop.command(step, path, path, path, path, nice=True, timed=True,
                                   rust_binary=path / "timed-rust")
            self.assertIn("SEGGPT_I31_TIMED=1", args)
            self.assertTrue(any(arg.endswith(mount) for arg in args))
            self.assertIn("seggpt-i31-desktop:python" if language == "python"
                          else "seggpt-i31-desktop:cli", args)

    def test_waits_for_available_memory_and_idle_docker(self):
        self.assertTrue(callable(getattr(desktop, "wait_for_host", None)))
        with (
            patch.object(desktop, "host_memory_kib", side_effect=(5, 8, 8)),
            patch.object(desktop, "GIB_KIB", 1),
            patch.object(desktop.subprocess, "check_output", side_effect=("neighbor\n", "")) as ps,
            patch.object(desktop, "sleep") as sleep,
        ):
            desktop.wait_for_host(8)
        self.assertEqual(ps.call_count, 2)
        self.assertEqual(sleep.call_count, 2)

    def test_memory_pressure_archives_attempt_and_retries_once_host_recovers(self):
        self.assertTrue(callable(getattr(desktop, "run_measurement", None)))
        with tempfile.TemporaryDirectory() as temp:
            destination = Path(temp) / "run"
            step = desktop.Run("python", "cuda", 8, 0)
            attempts = []

            def execute(*args):
                destination.mkdir()
                attempts.append(destination)
                if len(attempts) == 1:
                    (destination / "container.log").write_text("memory pressure")
                    raise desktop.HostMemoryPressure("memory pressure")

            with patch.object(desktop, "execute", side_effect=execute):
                desktop.run_measurement(step, [], destination, resume=True)
            self.assertEqual(len(attempts), 2)
            archived, = (Path(temp) / "attempts").glob("*/run/container.log")
            self.assertEqual(archived.read_text(), "memory pressure")

    def test_resume_keeps_completed_results_and_archives_partial_attempts(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            completed = root / "completed"
            completed.mkdir()
            (completed / "result.json").write_text(json.dumps({
                "warmup": 5,
                "statistics": {key: {"samples_ms": [1] * 100}
                               for key in ("session_ms", "end_to_end_ms")},
            }))
            incomplete = root / "incomplete"
            incomplete.mkdir()
            (incomplete / "container.log").write_text("interrupted")
            self.assertTrue(callable(getattr(desktop, "resume_destination", None)))
            self.assertFalse(desktop.resume_destination(completed))
            self.assertTrue(desktop.resume_destination(incomplete))
            self.assertTrue(desktop.resume_destination(root / "new"))
            self.assertFalse(incomplete.exists())
            archived, = (root / "attempts").glob("*/incomplete/container.log")
            self.assertEqual(archived.read_text(), "interrupted")
            self.assertTrue((completed / "result.json").is_file())
            malformed = root / "malformed"
            malformed.mkdir()
            (malformed / "result.json").write_text("{}")
            self.assertTrue(desktop.resume_destination(malformed))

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
                def start(command, *, stdout, stderr, env):
                    self.assertIn("--loop-ms=50", command)
                    self.assertEqual(env["TZ"], "UTC")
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
