"""把 WSL 主機與受測容器的累計 CPU 時間對齊。"""
import os
from pathlib import Path
import subprocess


def host_busy_usec(stat, ticks_per_second):
    fields = next(line.split() for line in stat.splitlines() if line.startswith("cpu "))
    values = list(map(int, fields[1:]))
    busy = sum(values[index] for index in (0, 1, 2, 5, 6))
    return busy * 1_000_000 // ticks_per_second


def cgroup_usage_usec(stat):
    return next(int(line.split()[1]) for line in stat.splitlines() if line.startswith("usage_usec "))


def cpu_stat_path(proc_cgroup, root):
    for line in proc_cgroup.splitlines():
        if line.startswith("0::/"):
            path = Path(line[4:])
            if path.parts and ".." not in path.parts and not path.is_absolute():
                return root / path / "cpu.stat"
    return None


def process_tree_ticks(proc, leader):
    pending, seen = [leader], set()
    total = 0
    while pending:
        pid = pending.pop()
        if pid in seen:
            continue
        seen.add(pid)
        process = proc / str(pid)
        try:
            fields = (process / "stat").read_text().rsplit(")", 1)[1].split()
        except FileNotFoundError:
            if pid == leader:
                raise
            continue
        # 欄位含程序所有執行緒和已回收子程序的 CPU 時間。
        total += sum(map(int, fields[11:15]))
        for children in (process / "task").glob("*/children"):
            try:
                pending.extend(map(int, children.read_text().split()))
            except FileNotFoundError:
                continue
    return total


class Counters:
    def __init__(self, name):
        self.name = name
        self.pid = None
        self.cpu_stat = None
        self.ticks_per_second = os.sysconf("SC_CLK_TCK")

    def container_usage(self):
        try:
            if self.pid is None:
                result = subprocess.run(
                    ["docker", "inspect", "--format", "{{.State.Pid}} {{.Id}}", self.name],
                    capture_output=True, text=True, timeout=2,
                )
                if result.returncode:
                    return None, None
                pid, container_id = result.stdout.split()
                pid = int(pid)
                if not pid:
                    return None, None
                proc_cgroup = Path(f"/proc/{pid}/cgroup").read_text()
                # 未委派 cgroup 的 rootless Docker 可能與其他程序共用 cgroup。
                if container_id in proc_cgroup:
                    self.cpu_stat = cpu_stat_path(proc_cgroup, Path("/sys/fs/cgroup"))
                self.pid = pid
            if self.cpu_stat is not None:
                return cgroup_usage_usec(self.cpu_stat.read_text()), "cgroup_v2"
            ticks = process_tree_ticks(Path("/proc"), self.pid)
            return ticks * 1_000_000 // self.ticks_per_second, "process_tree"
        except (OSError, StopIteration, ValueError, subprocess.TimeoutExpired):
            return None, None

    def snapshot(self):
        container, source = self.container_usage()
        host = host_busy_usec(Path("/proc/stat").read_text(), self.ticks_per_second)
        return {"host_busy_usec": host, "container_cpu_usec": container, "container_cpu_source": source}


def external_intervals(samples):
    intervals = []
    for before, after in zip(samples, samples[1:]):
        dt = after["seconds"] - before["seconds"]
        fields = ("host_busy_usec", "container_cpu_usec")
        if dt <= 0 or any(row.get(key) is None for key in fields for row in (before, after)):
            continue
        if before.get("container_cpu_source") != after.get("container_cpu_source"):
            continue
        host, container = (after[key] - before[key] for key in fields)
        if host < 0 or container < 0:
            continue
        intervals.append((dt, max(0, host - container) / (dt * 1_000_000)))
    return intervals
