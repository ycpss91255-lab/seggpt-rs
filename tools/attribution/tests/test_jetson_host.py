from contextlib import contextmanager
from datetime import datetime
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from tools.attribution import desktop, jetson_host


@contextmanager
def jetson():
    with patch.object(desktop, "HOST", "jetson"):
        yield


class JetsonHostTest(unittest.TestCase):
    def test_container_uses_cdi_without_wsl_or_runtime_override(self):
        with jetson():
            args = desktop.container("cell")
        self.assertEqual(args[:2], ["docker", "run"])
        self.assertIn("nvidia.com/gpu=all", args)
        for desktop_only in ("/dev/dxg", "--runtime", "/usr/lib/wsl:/usr/lib/wsl:ro"):
            self.assertNotIn(desktop_only, args)
        self.assertEqual(args[args.index("--network") + 1], "none")
        # 冒煙測試：15 GiB 在統一記憶體上 N=8 CUDA 會 OOM，兩端同設 28 GiB 才完成。
        self.assertIn(f"SEGGPT_N8_ARENA_BYTES={28 * 1024**3}", args)
        self.assertEqual(jetson_host.container("cell", network="host")[
            jetson_host.container("cell", network="host").index("--network") + 1], "host")

    def test_python_command_runs_repo_inference_and_only_tf32_cells_unset_override(self):
        root = Path("/work")
        with jetson():
            tf32 = desktop.command(desktop.Run("python", "cuda-tf32", 1, 0), root, root, root, root,
                                   nice=True, timed=True)
            fp32 = desktop.command(desktop.Run("python", "cuda", 1, 0), root, root, root, root, nice=True)
        for args in (tf32, fp32):
            image = args.index(jetson_host.IMAGE)
            self.assertEqual(args[image - 2:image], ["--entrypoint", "env"])
            self.assertIn(f"{desktop.ROOT}:/app:ro", args)
            self.assertIn("PYTHONPATH=/app", args)
            self.assertIn("nvidia.com/gpu=all", args)
            tail = args[image + 1:]
            self.assertEqual(tail[tail.index("nice"):tail.index("nice") + 6],
                             ["nice", "-n", "10", "python3", "-m", "tools.attribution.inference"])
        self.assertEqual(tf32[tf32.index(jetson_host.IMAGE) + 1:][:2], ["-u", "NVIDIA_TF32_OVERRIDE"])
        self.assertNotIn("-u", fp32[fp32.index(jetson_host.IMAGE) + 1:])
        self.assertIn("SEGGPT_I31_TIMED=1", tf32)

    def test_rust_command_mounts_jetson_build_and_keeps_tensorrt_fp32(self):
        root = Path("/work")
        with jetson():
            args = desktop.command(desktop.Run("rust", "tensorrt-context", 2, 1), root, root, root, root,
                                   rust_binary=root / "seggpt_rs")
            with self.assertRaises(ValueError):
                desktop.command(desktop.Run("rust", "cuda", 1, 0), root, root, root, root)
        self.assertIn("/work/seggpt_rs:/usr/local/bin/seggpt_rs:ro", args)
        # EPContext 與 engine 是指向 /ws/cache 的絕對 symlink。
        self.assertIn(f"{jetson_host.WORKSPACE}/cache:/ws/cache:ro", args)
        self.assertIn("NVIDIA_TF32_OVERRIDE=0", args)
        tail = args[args.index(jetson_host.IMAGE) + 1:]
        self.assertEqual(tail[0], "seggpt_rs")
        self.assertIn("--measure", tail)

    def test_no_desktop_time_window_or_holidays(self):
        holiday = datetime(2027, 1, 1, 23, 30, tzinfo=desktop.TAIPEI)
        with jetson():
            self.assertEqual(desktop.next_start(holiday, 3600), holiday)
            self.assertFalse(desktop.overrun(holiday, holiday, 7200))
        self.assertNotEqual(desktop.next_start(holiday, 3600), holiday)

    def test_gr3d_parses_jetpack7_line(self):
        self.assertEqual(jetson_host.gr3d("RAM 1/2MB CPU [1%@729] GR3D_FREQ 99% cpu@62C"), 99)
        self.assertEqual(jetson_host.gr3d("RAM 1/2MB GR3D_FREQ 0%@[1300] cpu@62C"), 0)
        self.assertIsNone(jetson_host.gr3d("RAM 1/2MB"))

    def test_wait_for_host_uses_load_and_gpu_not_docker_ps(self):
        with (jetson(), patch.object(desktop, "host_memory_kib", return_value=64 * 1024**2),
              patch.object(desktop.os, "getloadavg", side_effect=((3.0, 0, 0), (1.0, 0, 0), (1.0, 0, 0))),
              patch.object(jetson_host, "sample_gr3d", side_effect=(50, 2)) as gpu,
              patch.object(desktop.subprocess, "check_output") as ps,
              patch.object(desktop, "sleep") as sleep):
            desktop.wait_for_host(6, max_load=2)
        ps.assert_not_called()
        self.assertEqual(gpu.call_count, 2)
        self.assertEqual(sleep.call_count, 2)

    def test_qualify_gives_up_after_ten_minutes_so_the_lock_is_released(self):
        moments = iter([0, 0, 300, 300, 601, 601])
        with (jetson(), patch.object(desktop, "monotonic", side_effect=lambda: next(moments)),
              patch.object(desktop, "host_memory_kib", return_value=64 * 1024**2),
              patch.object(desktop.os, "getloadavg", return_value=(5.0, 0, 0)),
              patch.object(jetson_host, "sample_gr3d", return_value=0),
              patch.object(desktop, "sleep")):
            with self.assertRaises(desktop.WindowClosed):
                desktop.qualify(1800, 6)

    def test_shared_lock_writes_and_clears_owner(self):
        with tempfile.TemporaryDirectory() as temp:
            lock = Path(temp) / "measure.lock"
            with (jetson(), patch.object(jetson_host, "LOCK", lock),
                  patch.object(jetson_host, "OWNER", lock.with_name("measure.owner"))):
                with desktop.desktop_lock(nonblocking=True) as acquired:
                    self.assertTrue(acquired)
                    owner = lock.with_name("measure.owner").read_text()
                    self.assertIn("issue=#46", owner)
                    self.assertIn("expected_end=", owner)
                self.assertEqual(lock.with_name("measure.owner").read_text(), "")

    def test_gpu_monitor_keeps_raw_tegrastats_and_devfreq_samples(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            freq = root / "cur_freq"
            freq.write_text("1300500000\n")
            fake = [sys.executable, "-u", "-c",
                    "import time\nwhile True: print('RAM 1/2MB GR3D_FREQ 40% VDD_GPU_SOC 100mW/100mW', flush=True); time.sleep(.05)"]
            with (jetson(), patch.object(jetson_host, "TEGRASTATS", fake),
                  patch.object(jetson_host, "DEVFREQ", freq), patch.object(jetson_host, "PERIOD", .05)):
                with desktop.monitor_gpu(root):
                    __import__("time").sleep(.4)
            raw = (root / "host-tegrastats.tsv").read_text().splitlines()
            self.assertTrue(raw and all("\tRAM " in line for line in raw))
            self.assertIn("\t1300500000", (root / "host-gpufreq.tsv").read_text())

    def test_gpu_start_temperature_reads_gpu_thermal_zone(self):
        with tempfile.TemporaryDirectory() as temp:
            for index, (kind, milli) in enumerate((("cpu-thermal", "50000"), ("gpu-thermal", "61625"))):
                zone = Path(temp) / f"thermal_zone{index}"
                zone.mkdir()
                (zone / "type").write_text(kind + "\n")
                (zone / "temp").write_text(milli + "\n")
            with jetson(), patch.object(jetson_host, "THERMAL", Path(temp)):
                reading = desktop.gpu_start_temperature()
        self.assertEqual(reading["temperature_c"], 61.625)
        self.assertIn("timestamp_utc", reading)


if __name__ == "__main__":
    unittest.main()
