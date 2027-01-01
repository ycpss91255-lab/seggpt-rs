"""Run sustained paired HTTP load and preserve request, RSS and GPU samples."""
import argparse
import csv
from dataclasses import dataclass
import json
import os
from pathlib import Path
import subprocess
from statistics import median
from threading import Event, Thread
from time import monotonic, sleep, time

from tools.attribution import desktop, desktop_report, jetson_host, round2_http_load

PYTHON_IMAGE = "seggpt-i31-desktop:python"
RUST_IMAGE = "seggpt-local-i31:rust"


@dataclass(frozen=True)
class Run:
    language: str
    ep: str
    n: int
    parallel: int
    repeat: int

    @property
    def name(self):
        return f"seggpt-local-i31-http-{self.language}-{self.ep}-n{self.n}-p{self.parallel}-r{self.repeat}"


def plan():
    return [Run(language, "cuda", 1, 1, repeat)
            for repeat in (1, 2, 3)
            for language in (("python", "rust") if repeat % 2 else ("rust", "python"))]


def split_cpus(cpus):
    ordered = sorted(cpus)
    if len(ordered) < 3:
        raise ValueError("need at least three available CPUs for service and driver")
    return ",".join(map(str, ordered[:-2])), ",".join(map(str, ordered[-2:]))


def service(step, model, cpus):
    args = desktop.container(step.name)
    args[args.index("--label") + 1] = "seggpt.local=i31"
    args[2:2] = ["--cpuset-cpus", cpus, "-e", "SEGGPT_MEMORY_EXPERIMENT=trim"]
    models = "/models"
    if desktop.HOST == "jetson":
        return args + jetson_service(step, model, models)
    if step.language == "python":
        args += ["-v", f"{desktop.ROOT}:/round2:ro", "-e", "PYTHONPATH=/round2:/opt/python",
                 "-v", f"{model.parent}:{models}:ro", "--entrypoint", "nice", PYTHON_IMAGE,
                 "-n", "10", "python3", "-m", "tools.attribution.round2_http_service",
                 "--models", models, "--n", str(step.n), "--ep", step.ep]
    else:
        suffix = "_ctx" if step.ep == "tensorrt-context" else ""
        if suffix:
            args += ["-v", f"{model.parent / 'engines'}:{models}/engines:ro"]
        args += ["-v", f"{model}:{models}/instance_n{step.n}{suffix}.onnx:ro",
                 "--entrypoint", "nice", RUST_IMAGE, "-n", "10", "seggpt-http"]
        args += ["--tensorrt-context"] if suffix else ["--ep", "cuda"]
        args += [models, "instance", str(step.n)]
    return args


def jetson_service(step, model, models):
    """Jetson 單一映像；Rust 掛 jetson feature 建置的 seggpt-http，EPContext 以實體檔掛載。"""
    if step.language == "python":
        # contexts 目錄的 EPContext 與 engine 是指向 /ws/cache 的絕對 symlink。
        cache = (["-v", f"{jetson_host.WORKSPACE}/cache:/ws/cache:ro"]
                 if step.ep == "tensorrt-context" else [])
        return cache + ["-v", f"{desktop.ROOT}:/round2:ro", "-e", "PYTHONPATH=/round2",
                "-v", f"{model.parent}:{models}:ro", "--entrypoint", "nice", jetson_host.IMAGE,
                "-n", "10", "python3", "-m", "tools.attribution.round2_http_service",
                "--models", models, "--n", str(step.n), "--ep", step.ep]
    args = ["-v", f"{jetson_host.rust_binary('seggpt-http')}:/usr/local/bin/seggpt-http:ro"]
    if step.ep == "tensorrt-context":
        context, engine = jetson_host.context_files(step.n)
        args += ["-v", f"{context}:{models}/instance_n{step.n}_ctx.onnx:ro",
                 "-v", f"{engine}:{models}/engine_n{step.n}.engine:ro"]
    else:
        args += ["-v", f"{model}:{models}/instance_n{step.n}.onnx:ro"]
    args += ["--entrypoint", "nice", jetson_host.IMAGE, "-n", "10", "seggpt-http"]
    args += ["--tensorrt-context"] if step.ep == "tensorrt-context" else ["--ep", "cuda"]
    return args + [models, "instance", str(step.n)]


def driver(step, body_path, cpus, flags):
    if desktop.HOST == "jetson":
        return ["docker", "run", "--rm", "--name", step.name + "-driver",
                "--label", "seggpt.local=i31", "--network", f"container:{step.name}",
                "--cpuset-cpus", cpus, "-v", f"{desktop.ROOT}:/round2:ro",
                "-v", f"{body_path}:/body:ro", "-e", "PYTHONPATH=/round2",
                "--entrypoint", "nice", jetson_host.IMAGE, "-n", "10", "python3", "-m",
                "tools.attribution.round2_http_load", "--body", "/body", *flags]
    return ["docker", "run", "--rm", "--runtime", "runc", "--name", step.name + "-driver",
            "--label", "seggpt.local=i31", "--network", f"container:{step.name}",
            "--cpuset-cpus", cpus, "-v", f"{desktop.ROOT}:/round2:ro",
            "-v", f"{body_path}:/body:ro", "-e", "PYTHONPATH=/round2",
            "--entrypoint", "nice", PYTHON_IMAGE, "-n", "10", "python3", "-m",
            "tools.attribution.round2_http_load", "--body", "/body", *flags]


def start_pid(step, child):
    end = monotonic() + 120
    while child.poll() is None and monotonic() < end:
        result = subprocess.run(["docker", "inspect", "--format", "{{.State.Pid}}", step.name],
                                capture_output=True, text=True, timeout=10)
        if result.returncode == 0 and result.stdout.strip().isdigit() and int(result.stdout) > 0:
            return int(result.stdout)
        sleep(0.5)
    raise RuntimeError("HTTP service did not start")


def gpu_points(path):
    with path.open(newline="") as source:
        rows = csv.DictReader(source, skipinitialspace=True)
        keys = {key.split()[0]: key for key in rows.fieldnames or () if key.strip()}
        for row in rows:
            timestamp = desktop_report.gpu_timestamp(row.get(keys.get("timestamp")) or "", 0)
            if timestamp is not None:
                yield {
                    "unix": timestamp,
                    "temperature_c": desktop_report.numeric(row.get(keys.get("temperature.gpu"))),
                    "sm_mhz": desktop_report.numeric(row.get(keys.get("clocks.sm"))),
                }


def gpu_minutes(points, start, duration):
    points = list(points)
    buckets = []
    for second in range(0, duration, 60):
        low, high = start + second, start + min(second + 60, duration)
        selected = [point for point in points if low <= point["unix"] < high]
        row = {"second": second}
        for metric in ("temperature_c", "sm_mhz"):
            values = [point[metric] for point in selected if point[metric] is not None]
            row[metric] = median(values) if values else None
        buckets.append(row)
    return buckets


def run_one(step, model, body, target, *, rate, duration):
    result_path = target / "result.json"
    if result_path.is_file():
        return
    def work():
        return load_service(step, model, body, target, rate, duration)

    desktop.run_cell(duration + 360, work, retry=lambda: desktop.archive_cell([target], "window"))


def load_flags(rate, duration, parallel):
    mode = ["--fixed-concurrency"] if rate is None else ["--rate", str(rate)]
    return [*mode, "--duration", str(duration), "--parallel", str(parallel)]


def load_service(step, model, body, target, rate, duration):
    result_path = target / "result.json"
    target.mkdir(parents=True, exist_ok=True)
    body_path = target / "request.bin"
    body_path.write_bytes(body)
    service_cpus, driver_cpus = split_cpus(os.sched_getaffinity(0))
    with (desktop.watched(service(step, model, service_cpus), seconds=duration + 300) as (cmd, stop_service),
          (target / "service.log").open("w") as service_log):
        child = subprocess.Popen(cmd,
                                 stdout=service_log, stderr=subprocess.STDOUT)
        stop = Event()
        sampler = None
        rss = []
        started = False
        try:
            pid = start_pid(step, child)
            started = True
            readiness = (
                "import time, urllib.request; "
                "u='http://127.0.0.1:8888/healthz'; "
                "exec('for _ in range(300):\\n try:\\n  urllib.request.urlopen(u,timeout=1).close(); break"
                "\\n except OSError: time.sleep(.5)\\nelse: raise SystemExit(1)')"
            )
            readiness_args = driver(step, body_path, driver_cpus, [])
            readiness_args[readiness_args.index("-m"):] = ["-c", readiness]
            with desktop.watched(readiness_args, seconds=duration + 270) as (ready, _):
                subprocess.run(ready, check=True, timeout=180)
            flags = load_flags(rate, duration, step.parallel)

            def sample():
                while not stop.is_set():
                    try:
                        lines = Path(f"/proc/{pid}/status").read_text().splitlines()
                        value = next(int(line.split()[1]) for line in lines if line.startswith("VmRSS:"))
                        rss.append({"unix": time(), "rss_kib": value})
                    except (OSError, StopIteration):
                        pass
                    stop.wait(0.5)

            sampler = Thread(target=sample)
            sampler.start()
            with desktop.monitor_gpu(target):
                with desktop.watched(driver(step, body_path, driver_cpus, flags),
                                     seconds=duration + 90, duration=duration) as (load, _):
                    data = subprocess.check_output(load, text=True, timeout=duration + 60)
            result = json.loads(data)
            result.update(rate=rate, service_cpus=service_cpus, driver_cpus=driver_cpus, rss=rss)
            loaded_duration = result["duration_seconds"]
            start = result["started_unix"]
            points = (jetson_host.gpu_points(target) if desktop.HOST == "jetson"
                      else gpu_points(target / "gpu-samples.csv"))
            result["gpu_minutes"] = gpu_minutes(points, start, loaded_duration)
            successes = sum(row["status"] == 200 for row in result["samples"])
            result["inference_window"] = {
                "start_unix_seconds": start, "end_unix_seconds": start + loaded_duration,
                "gpu_timestamp_offset_minutes": 0, "inferences": successes,
                "gpu_sample_period_seconds": (jetson_host.PERIOD if desktop.HOST == "jetson"
                                              else desktop.GPU_SAMPLE_PERIOD_MS / 1000),
            }
            desktop.write_json(result_path, result)
        finally:
            stop.set()
            if sampler:
                sampler.join()
            if started or child.poll() is None:
                stop_service()
            child.wait(timeout=15)


def request(data, n):
    case = json.loads((data / "cases.json").read_text())[0]
    ref = case["refs"][0]
    return round2_http_load.multipart((data / case["target"]).read_bytes(),
                                     [(data / ref["image"]).read_bytes()] * n,
                                     [(data / ref["mask"]).read_bytes()] * n)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("data", "models", "output"):
        parser.add_argument(f"--{name}", required=True, type=lambda path: Path(path).resolve())
    parser.add_argument("--rate", type=float, default=2)
    args = parser.parse_args()
    for step in plan():
        run_one(step, args.models / "seggpt_n1.onnx", request(args.data, 1),
                args.output / step.name, rate=args.rate, duration=600)


if __name__ == "__main__":
    main()
