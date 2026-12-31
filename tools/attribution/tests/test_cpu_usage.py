from importlib.util import find_spec
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from tools.attribution import desktop


class CPUUsageTest(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(find_spec("tools.attribution.cpu_usage"))
        from tools.attribution import cpu_usage
        self.cpu = cpu_usage

    def test_host_busy_excludes_idle_wait_steal_and_duplicate_guest_ticks(self):
        stat = "cpu 125 7 38 300 91 3 4 8 22 2\ncpu0 0 0 0 0\n"
        self.assertEqual(self.cpu.host_busy_usec(stat, 100), 1_770_000)
        self.assertEqual(self.cpu.cgroup_usage_usec("usage_usec 3456\nuser_usec 3000\n"), 3456)

    def test_cpu_subtraction_requires_two_samples_from_container(self):
        rows = [
            {"seconds": 0, "host_busy_usec": 500_000, "container_cpu_usec": None},
            {"seconds": 1, "host_busy_usec": 3_000_000, "container_cpu_usec": 2_000_000},
            {"seconds": 2, "host_busy_usec": 6_000_000, "container_cpu_usec": 4_000_000},
            {"seconds": 3, "host_busy_usec": 7_000_000, "container_cpu_usec": None},
        ]
        self.assertEqual(self.cpu.external_intervals(rows), [(1, 1.0)])

    def test_container_path_requires_a_real_cgroup_v2_subgroup(self):
        root = Path("/sys/fs/cgroup")
        self.assertIsNone(self.cpu.cpu_stat_path("0::/\n", root))
        self.assertIsNone(self.cpu.cpu_stat_path("1:cpu:/container\n", root))
        self.assertEqual(self.cpu.cpu_stat_path("0::/user.slice/container\n", root),
                         root / "user.slice/container/cpu.stat")

    def test_process_tree_counts_threads_descendants_and_reaped_cpu(self):
        self.assertTrue(callable(getattr(self.cpu, "process_tree_ticks", None)))
        with tempfile.TemporaryDirectory() as directory:
            proc = Path(directory)
            for pid, times in ((20, (10, 5, 3, 2)), (21, (4, 3, 1, 1))):
                task = proc / str(pid) / "task" / str(pid)
                task.mkdir(parents=True)
                (task / "children").write_text("")
                fields = ["S"] + ["0"] * 10 + list(map(str, times))
                (task.parent.parent / "stat").write_text(f"{pid} (a ) name) " + " ".join(fields))
            thread = proc / "20/task/22"
            thread.mkdir()
            (thread / "children").write_text("21")
            self.assertEqual(self.cpu.process_tree_ticks(proc, 20), 29)

    def test_subtraction_skips_interval_with_a_changed_counter_source(self):
        rows = [
            {"seconds": 0, "host_busy_usec": 0, "container_cpu_usec": 0,
             "container_cpu_source": "cgroup_v2"},
            {"seconds": 1, "host_busy_usec": 2_000_000, "container_cpu_usec": 1_000_000,
             "container_cpu_source": "process_tree"},
        ]
        self.assertEqual(self.cpu.external_intervals(rows), [])

    def test_quiet_gate_resets_on_any_busy_sample_before_full_window(self):
        with (
            patch.object(desktop, "host_memory_kib", return_value=8 * desktop.GIB_KIB),
            patch.object(desktop.os, "getloadavg", return_value=(2, 0, 0)),
            patch.object(desktop.subprocess, "check_output", side_effect=("", "busy", "", "", "")),
            patch.object(desktop, "monotonic", side_effect=(0, 30, 60, 90, 120)),
            patch.object(desktop, "sleep") as sleep,
        ):
            desktop.wait_for_host(8, max_load=2, quiet_seconds=60)
        self.assertEqual(sleep.call_count, 4)

    def test_docker_query_failure_restarts_full_quiet_window(self):
        command = ["docker", "ps", "-q"]
        for error in (subprocess.CalledProcessError(1, command),
                      subprocess.TimeoutExpired(command, 15)):
            elapsed = []
            with (
                self.subTest(error=type(error).__name__),
                patch.object(desktop, "host_memory_kib", return_value=8 * desktop.GIB_KIB),
                patch.object(desktop.os, "getloadavg", return_value=(2, 0, 0)),
                patch.object(subprocess, "check_output", side_effect=("", "", error, "", "", "")) as ps,
                patch.object(desktop, "monotonic", side_effect=(0, 30, 60, 80, 139, 140)),
                patch.object(desktop, "sleep") as sleep,
            ):
                try:
                    desktop.wait_for_host(8, max_load=2, quiet_seconds=60, check=elapsed.append)
                except subprocess.SubprocessError as exc:
                    self.fail(f"Docker 查詢失敗後未重試：{exc}")
                self.assertEqual(elapsed, [0, 30, 0, 0, 59, 60])
                self.assertEqual(sleep.call_count, 5)
                sleep.assert_called_with(5)
                ps.assert_called_with(command, text=True, timeout=15)
