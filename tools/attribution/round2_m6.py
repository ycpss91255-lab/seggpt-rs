"""Run sustained paired HTTP load and preserve request, RSS and GPU samples."""
import argparse
from contextlib import ExitStack, contextmanager
import csv
from dataclasses import dataclass
import json
import os
import socket
from pathlib import Path
import subprocess
from statistics import median
from threading import Event, Thread
from time import monotonic, sleep, time

from tools.attribution import desktop, desktop_report, jetson_host, round2_http_load

BASE_PORT = 8888
PYTHON_IMAGE = "seggpt-i31-desktop:python"
RUST_IMAGE = "seggpt-local-i31:rust"


@dataclass(frozen=True)
class Run:
    language: str
    ep: str
    n: int
    parallel: int
    repeat: int
    workers: int = 1
    host_network = False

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


def service(step, model, cpus, index=0):
    name = step.name if index == 0 else f"{step.name}-w{index}"
    args = desktop.container(name)
    if desktop.HOST == "jetson" and step.host_network:
        args[args.index("--network") + 1] = "host"
    elif index:
        args[args.index("--network") + 1] = f"container:{step.name}"
    args[2:2] = ["-e", f"SEGGPT_HTTP_BIND=127.0.0.1:{BASE_PORT + index}"]
    if step.language == "python":
        args[2:2] = ["-e", "SEGGPT_WORKSPACE=/ws"]
    args[args.index("--label") + 1] = desktop.local_label()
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
                "--label", desktop.local_label(), "--network", "host" if step.host_network else f"container:{step.name}",
                "--cpuset-cpus", cpus, "-v", f"{desktop.ROOT}:/round2:ro",
                "-v", f"{body_path}:/body:ro", "-e", "PYTHONPATH=/round2",
                "--entrypoint", "nice", jetson_host.IMAGE, "-n", "10", "python3", "-m",
                "tools.attribution.round2_http_load", "--body", "/body", *flags]
    return ["docker", "run", "--rm", "--runtime", "runc", "--name", step.name + "-driver",
            "--label", desktop.local_label(), "--network", f"container:{step.name}",
            "--cpuset-cpus", cpus, "-v", f"{desktop.ROOT}:/round2:ro",
            "-v", f"{body_path}:/body:ro", "-e", "PYTHONPATH=/round2",
            "--entrypoint", "nice", PYTHON_IMAGE, "-n", "10", "python3", "-m",
            "tools.attribution.round2_http_load", "--body", "/body", *flags]


def start_pid(name, child):
    end = monotonic() + 120
    while child.poll() is None and monotonic() < end:
        result = subprocess.run(["docker", "inspect", "--format", "{{.State.Pid}}", name],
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


def check_ports(workers):
    # 使用 host 網路時先排除既有服務，避免把別人的 healthz 回應當成已就緒。
    for index in range(workers):
        with socket.socket() as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            probe.bind(("127.0.0.1", BASE_PORT + index))


@contextmanager
def service_pool(step, model, cpus, target, duration):
    # 每個容器各載入一個 session。先登記清理，再查詢 PID，啟動中斷也會逐一回收。
    if desktop.HOST == "jetson" and step.host_network:
        check_ports(step.workers)
    with ExitStack() as stack:
        processes = []
        for index in range(step.workers):
            args = service(step, model, cpus, index)
            cmd, stop = stack.enter_context(desktop.watched(args, seconds=duration + 300))
            log = target / ("service.log" if not index else f"service-{index}.log")
            stream = stack.enter_context(log.open("w"))
            child = subprocess.Popen(cmd, stdout=stream, stderr=subprocess.STDOUT)
            stack.callback(child.wait, timeout=15)
            stack.callback(stop)
            pid = start_pid(cmd[cmd.index("--name") + 1], child)
            processes.append((pid, child))
        yield processes


def worker_rss(pids, root=Path("/proc")):
    values = []
    for pid in pids:
        lines = (root / str(pid) / "status").read_text().splitlines()
        values.append(next(int(line.split()[1]) for line in lines if line.startswith("VmRSS:")))
    return {"unix": time(), "rss_kib": sum(values), "workers_kib": values}


def load_service(step, model, body, target, rate, duration):
    result_path = target / "result.json"
    target.mkdir(parents=True, exist_ok=True)
    body_path = target / "request.bin"
    body_path.write_bytes(body)
    service_cpus, driver_cpus = split_cpus(os.sched_getaffinity(0))
    with service_pool(step, model, service_cpus, target, duration) as processes:
        pids = [pid for pid, _ in processes]
        urls = [f"http://127.0.0.1:{BASE_PORT + i}/infer" for i in range(step.workers)]
        stop = Event()
        sampler = None
        rss = []
        try:
            readiness = "import sys; from tools.attribution.round2_http_load import wait_ready; wait_ready(sys.argv[1:])"
            readiness_args = driver(step, body_path, driver_cpus, [])
            readiness_args[readiness_args.index("-m"):] = ["-c", readiness, *urls]
            with desktop.watched(readiness_args, seconds=duration + 270) as (ready, _):
                subprocess.run(ready, check=True, timeout=180)
            if any(child.poll() is not None for _, child in processes):
                raise RuntimeError("HTTP worker 在就緒前退出")
            flags = load_flags(rate, duration, step.parallel)
            for url in urls:
                flags.extend(["--url", url])

            def sample():
                while not stop.is_set():
                    try:
                        rss.append(worker_rss(pids))
                    except (OSError, StopIteration):
                        pass
                    stop.wait(0.5)

            sampler = Thread(target=sample)
            sampler.start()
            with desktop.monitor_gpu(target):
                with desktop.watched(driver(step, body_path, driver_cpus, flags),
                                     seconds=duration + 90, duration=duration) as (load, _):
                    data = subprocess.check_output(load, text=True, timeout=duration + 60)
            if any(child.poll() is not None for _, child in processes):
                raise RuntimeError("HTTP worker 在量測中退出")
            result = json.loads(data)
            result.update(rate=rate, workers=step.workers, parallel=step.parallel,
                          mode="fixed-concurrency" if rate is None else "fixed-rate",
                          service_cpus=service_cpus, driver_cpus=driver_cpus, rss=rss)
            loaded_duration = result["duration_seconds"]
            start = result["started_unix"]
            points = (jetson_host.gpu_points(target) if desktop.HOST == "jetson"
                      else gpu_points(target / "gpu-samples.csv"))
            result["gpu_minutes"] = gpu_minutes(points, start, loaded_duration)
            successes = sum(row["completed"] for row in result["minutes"])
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
