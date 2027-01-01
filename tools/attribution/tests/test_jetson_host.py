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
        # Rust CLI 在 jetson feature 下預設 level 0；與 Python（ORT 預設 level 3）及正式 engine 一致。
        self.assertIn("SEGGPT_JETSON_TRT_PROFILE=level3", args)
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

    def test_shared_lock_blocks_instead_of_polling_so_short_gaps_are_not_missed(self):
        import fcntl
        from threading import Thread
        from time import sleep as pause

        with tempfile.TemporaryDirectory() as temp:
            lock = Path(temp) / "measure.lock"
            holder = lock.open("a")
            fcntl.flock(holder, fcntl.LOCK_EX)
            Thread(target=lambda: (pause(.3), fcntl.flock(holder, fcntl.LOCK_UN))).start()
            with (jetson(), patch.object(jetson_host, "LOCK", lock),
                  patch.object(jetson_host, "OWNER", lock.with_name("measure.owner"))):
                with desktop.desktop_lock(nonblocking=True) as acquired:
                    self.assertTrue(acquired)
            holder.close()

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

    def test_gpu_start_temperature_falls_back_to_tj_when_gpu_zone_has_no_data(self):
        with tempfile.TemporaryDirectory() as temp:
            for index, kind in enumerate(("gpu-thermal", "tj-thermal")):
                zone = Path(temp) / f"thermal_zone{index}"
                zone.mkdir()
                (zone / "type").write_text(kind + "\n")
                if kind == "tj-thermal":
                    (zone / "temp").write_text("45750\n")
                # 實機 gpu-thermal 的 temp 讀取回傳 ENODATA；此處以缺檔模擬 OSError。
            with jetson(), patch.object(jetson_host, "THERMAL", Path(temp)):
                reading = desktop.gpu_start_temperature()
        self.assertEqual(reading["temperature_c"], 45.75)
        self.assertEqual(reading["zone"], "tj-thermal")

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



class JetsonA6Test(unittest.TestCase):
    def test_context_engine_evidence_reads_the_real_jetson_engine(self):
        from tools.attribution import round2_a6

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            engine = root / "cache/engines/n1/TensorrtExecutionProvider_x_sm87.engine"
            engine.parent.mkdir(parents=True)
            engine.write_bytes(b"engine")
            desktop_engine = root / "contexts/engines/seggpt_n1_x.engine"
            desktop_engine.parent.mkdir(parents=True)
            desktop_engine.write_bytes(b"engine")
            with jetson(), patch.object(jetson_host, "WORKSPACE", root):
                self.assertEqual(round2_a6.context_engines(root / "contexts"), [engine])
            self.assertEqual(round2_a6.context_engines(root / "contexts"), [desktop_engine])



class JetsonM4Test(unittest.TestCase):
    def test_cpu_cells_drop_only_the_gpu_device_and_keep_isolation(self):
        from tools.attribution import round2_m4

        root = Path("/work")
        with jetson():
            for language in ("python", "rust"):
                args = round2_m4.command(desktop.Run(language, "cpu", 1, 0), root, root, root,
                                         root / "seggpt_rs", 4)
                self.assertNotIn("nvidia.com/gpu=all", args)
                self.assertNotIn("--device", args)
                self.assertEqual(args[args.index("--network") + 1], "none")
                self.assertIn(jetson_host.IMAGE, args)


class JetsonHttpTest(unittest.TestCase):
    def test_python_service_and_driver_use_the_shared_image_without_desktop_runtime(self):
        from tools.attribution import round2_m6

        step = round2_m6.Run("python", "cuda", 1, 1, 1)
        with jetson():
            service = round2_m6.service(step, Path("/work/seggpt_n1.onnx"), "0-9")
            driver = round2_m6.driver(step, Path("/work/body"), "10,11", [])
        for args in (service, driver):
            self.assertIn(jetson_host.IMAGE, args)
            self.assertNotIn(round2_m6.PYTHON_IMAGE, args)
            self.assertNotIn("--runtime", args)
        self.assertIn("nvidia.com/gpu=all", service)
        self.assertNotIn("nvidia.com/gpu=all", driver)
        self.assertEqual(driver[driver.index("--network") + 1], f"container:{step.name}")
        with jetson():
            context = round2_m6.service(round2_m6.Run("python", "tensorrt-context", 1, 1, 1),
                                        Path("/work/contexts/seggpt_n1.onnx"), "0-9")
        self.assertIn(f"{jetson_host.WORKSPACE}/cache:/ws/cache:ro", context)

    def test_rust_tensorrt_service_mounts_jetson_http_binary_context_and_engine(self):
        from tools.attribution import round2_m6

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            engine = root / "cache/engines/n2/x_sm87.engine"
            engine.parent.mkdir(parents=True)
            engine.write_bytes(b"engine")
            models = root / "cache/models"
            models.mkdir(parents=True)
            (models / "context_n2.onnx").write_bytes(b"context")
            (models / "engine_n2.engine").symlink_to("../engines/n2/x_sm87.engine")
            step = round2_m6.Run("rust", "tensorrt-context", 2, 4, 1)
            with jetson(), patch.object(jetson_host, "WORKSPACE", root):
                args = round2_m6.service(step, root / "contexts/seggpt_n2.onnx", "0-9")
        self.assertIn(f"{root}/cache/target-round2/release/seggpt-http:/usr/local/bin/seggpt-http:ro", args)
        self.assertIn(f"{models}/context_n2.onnx:/models/instance_n2_ctx.onnx:ro", args)
        self.assertIn(f"{engine}:/models/engine_n2.engine:ro", args)
        self.assertIn(jetson_host.IMAGE, args)
        self.assertEqual(args[-4:], ["--tensorrt-context", "/models", "instance", "2"])

    def test_gpu_points_combine_tegrastats_temperature_and_devfreq(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "host-tegrastats.tsv").write_text(
                "100.0\tRAM 1/2MB GR3D_FREQ 99% cpu@62C gpu@61.5C tj@63C\n"
                "101.0\tRAM 1/2MB GR3D_FREQ 99% gpu@62C\n")
            (root / "host-gpufreq.tsv").write_text("100.2\t1300500000\n100.7\terror x\n")
            points = list(jetson_host.gpu_points(root))
        self.assertEqual([point["unix"] for point in points], [100.0, 100.2, 101.0])
        self.assertEqual(points[0]["temperature_c"], 61.5)
        self.assertIsNone(points[0]["sm_mhz"])
        self.assertEqual(points[1]["sm_mhz"], 1300.5)
        self.assertIsNone(points[1]["temperature_c"])

if __name__ == "__main__":
    unittest.main()
