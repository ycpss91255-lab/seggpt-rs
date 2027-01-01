"""GPU 與主機取樣、時間窗統計及能耗積分。"""

from collections import Counter
import json
from pathlib import Path
from statistics import median
import subprocess
from threading import Event, Lock, Thread
from time import time


FIELDS = {
    "timestamp": "driver_timestamp", "utilization.gpu": "utilization_percent",
    "temperature.gpu": "temperature_c", "power.draw": "power_w", "clocks.sm": "sm_mhz",
    "clocks.gr": "graphics_mhz", "pstate": "pstate", "clocks_event_reasons.active": "clock_event_reasons",
}
TEXT = {"driver_timestamp", "pstate", "clock_event_reasons"}
PERIOD_MS = 200
MAX_GAP = 1.0


def parse_gpu(line, received):
    values = [value.strip() for value in line.split(",")]
    if len(values) != len(FIELDS) or not values[0][:1].isdigit():
        return None
    row = {"time": received}
    for key, value in zip(FIELDS.values(), values):
        if key in TEXT:
            row[key] = value
            continue
        try:
            row[key] = float(value)
        except ValueError:
            row[key] = None
    return row


def energy(points, start, end, count):
    points = [point for point in points if point.get("power_w") is not None]
    joules = covered = 0
    peak = None
    for point, following in zip(points, points[1:]):
        seconds = min(end, following["time"], point["time"] + MAX_GAP) - max(start, point["time"])
        if seconds <= 0:
            continue
        joules += point["power_w"] * seconds
        covered += seconds
        peak = max(peak or 0, point["power_w"])
    if not covered:
        return None
    return {"joules": joules, "joules_per_inference": joules / count, "average_w": joules / covered,
            "peak_w": peak, "coverage_fraction": covered / (end - start)}


def spread(values):
    values = [value for value in values if value is not None]
    return {"median": median(values), "min": min(values), "max": max(values)} if values else None


def window(gpu, system, start, end, big_cores):
    gpu = [point for point in gpu if start <= point["time"] <= end]
    system = [point for point in system if start <= point["time"] <= end]
    cores = [point["worker_cpu"] for point in system if point.get("worker_cpu") is not None]
    return {
        **{key: spread([point.get(key) for point in gpu])
           for key in ("sm_mhz", "temperature_c", "utilization_percent", "power_w")},
        **{key: spread([point.get(key) for point in system])
           for key in ("load1", "cpu_busy", "mem_available_kib", "soc_temperature_c")},
        "clock_event_reasons": dict(Counter(point["clock_event_reasons"] for point in gpu
                                            if point.get("clock_event_reasons"))),
        "worker_big_core_fraction": sum(core in big_cores for core in cores) / len(cores) if cores else None,
        "gpu_samples": len(gpu),
    }


def busy_fraction(before, after):
    first, second = ([int(value) for value in text.split("\n", 1)[0].split()[1:9]] for text in (before, after))
    difference = [end - start for start, end in zip(first, second)]
    total = sum(difference)
    return 1 - (difference[3] + difference[4]) / total if total else 0.0


def big_cores(root=Path("/sys/devices/system/cpu")):
    speeds = {int(path.parts[-3][3:]): int(path.read_text())
              for path in root.glob("cpu[0-9]*/cpufreq/cpuinfo_max_freq")}
    return {core for core, speed in speeds.items() if speed == max(speeds.values())}


class Sampler:
    """整個佇列共用一個 nvidia-smi，避免每格重啟取樣程序。"""

    def __init__(self):
        self.lock = Lock()
        self.outputs = None
        self.worker = None
        self.latest = {}
        self.stop = Event()

    def __enter__(self):
        self.smi = subprocess.Popen(
            ["nvidia-smi", "--query-gpu=" + ",".join(FIELDS), "--format=csv,noheader,nounits",
             "-lms", str(PERIOD_MS)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        self.threads = [Thread(target=self.gpu), Thread(target=self.system)]
        for thread in self.threads:
            thread.start()
        return self

    def __exit__(self, *_):
        self.stop.set()
        self.smi.terminate()
        self.smi.wait()
        for thread in self.threads:
            thread.join()

    def write(self, name, row):
        with self.lock:
            self.latest[name] = row
            if self.outputs:
                self.outputs[name].write(json.dumps(row) + "\n")

    def record(self, directory):
        with self.lock:
            self.worker = None
            self.outputs = {name: (directory / f"{name}.jsonl").open("w") for name in ("gpu", "system")}

    def finish(self):
        with self.lock:
            outputs, self.outputs, self.worker = self.outputs, None, None
        for output in outputs.values():
            output.close()

    def gpu(self):
        for line in self.smi.stdout:
            if row := parse_gpu(line, time()):
                self.write("gpu", row)

    def system(self):
        previous = Path("/proc/stat").read_text()
        while not self.stop.wait(PERIOD_MS / 1000):
            current = Path("/proc/stat").read_text()
            memory = next(line for line in Path("/proc/meminfo").read_text().splitlines()
                          if line.startswith("MemAvailable:"))
            row = {"time": time(), "cpu_busy": busy_fraction(previous, current),
                   "load1": float(Path("/proc/loadavg").read_text().split()[0]),
                   "mem_available_kib": int(memory.split()[1]), "soc_temperature_c": zone_maximum()}
            previous = current
            if self.worker:
                try:
                    stat = Path(f"/proc/{self.worker}/stat").read_text().rsplit(")", 1)[1].split()
                    status = Path(f"/proc/{self.worker}/status").read_text()
                    row["worker_cpu"] = int(stat[36])
                    row["worker_rss_kib"] = int(status.split("VmRSS:")[1].split()[0])
                except (OSError, IndexError):
                    pass
            self.write("system", row)


def zone_maximum():
    values = []
    for path in Path("/sys/class/thermal").glob("thermal_zone*/temp"):
        try:
            values.append(int(path.read_text()) / 1000)
        except (OSError, ValueError):
            continue
    return max(values, default=None)
