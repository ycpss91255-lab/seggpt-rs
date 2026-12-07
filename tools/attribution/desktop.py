"""產生並依序執行桌機的成對量測。預設只輸出命令。"""
import argparse
from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import json
import os
from pathlib import Path
import shlex
import subprocess
from threading import Event, Thread
from time import monotonic

from tools.attribution.sampling import latency, load_summary
from tools.deploy_quant.measure import measure


EPS = ("cuda", "cuda-tf32", "tensorrt-context")
COUNTS = (1, 2, 4, 8)
GIB_KIB = 1024**2
ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Run:
    language: str
    ep: str
    n: int
    round: int

    @property
    def name(self):
        return f"seggpt-i31-desktop-{self.language}-{self.ep}-n{self.n}-r{self.round}"


def plan():
    return [
        Run(language, ep, n, repeat)
        for repeat in range(4)
        for n in COUNTS
        for ep in EPS
        for language in (("python", "rust") if repeat % 2 == 0 else ("rust", "python"))
    ]


def container(name):
    return [
        "docker", "run", "--rm", "--runtime", "runc", "--name", name,
        "--device", "/dev/dxg", "-v", "/usr/lib/wsl:/usr/lib/wsl:ro",
        "--network", "none", "--label", "seggpt.desktop=i31",
    ]


def command(step, data, models, contexts, output):
    args = container(step.name)
    args.extend(["-v", f"{data}:/ws/data:ro", "-v", f"{output}:/output",
                 "-e", "SEGGPT_WORKSPACE=/ws", "-e", "SEGGPT_OUTPUT=/output"])
    model_dir = "/models"
    if step.ep == "tensorrt-context":
        model_dir = "/contexts"
        args.extend(["-v", f"{contexts}:/contexts:ro", "-w", model_dir,
                     "-e", "NVIDIA_TF32_OVERRIDE=0"])
    else:
        args.extend(["-v", f"{models}:/models:ro"])
    if step.round:
        args.append("-i")
    if step.language == "python":
        args.extend(["-e", "PYTHONPATH=/app:/opt/python", "seggpt-i31-desktop:python",
                     "--models", model_dir, "--ep", step.ep, "--sweep", str(step.n)])
        if step.round:
            return args + ["--measure-case", f"sweep-n{step.n}"]
    else:
        args.extend(["seggpt-i31-desktop:cli", "--model-dir", model_dir, "--ep", step.ep,
                     "--sweep", "--n", str(step.n)])
        if step.round:
            return args + ["--measure", "--output", "/output"]
    return args + ["--warmup", "5", "--samples", "100", "--output", "/output"]


def prebuild_command(n, models, contexts, output):
    name = f"seggpt-i31-desktop-prebuild-n{n}"
    return container(name) + [
        "-e", "NVIDIA_TF32_OVERRIDE=0", "-e", "PYTHONPATH=/repo:/opt/python",
        "-v", f"{ROOT}:/repo:ro", "-v", f"{models}:/models:ro",
        "-v", f"{contexts}:/contexts", "-v", f"{output}:/output",
        "--entrypoint", "python3", "seggpt-i31-desktop:python",
        "-m", "tools.attribution.prebuild_context", "/models", "/contexts", str(n),
    ]


def available_kib(meminfo):
    return next(int(line.split()[1]) for line in meminfo.splitlines()
                if line.startswith("MemAvailable:"))


def require_memory(available):
    if available < 6 * GIB_KIB:
        raise RuntimeError(f"WSL 可用記憶體低於 6 GiB：{available / GIB_KIB:.2f} GiB")


@contextmanager
def monitor(name, *, start_gib):
    meminfo = Path("/proc/meminfo")
    available = available_kib(meminfo.read_text())
    require_memory(available)
    if available < start_gib * GIB_KIB:
        raise RuntimeError(f"WSL 可用記憶體須達 {start_gib} GiB 才開始此跑次")
    if subprocess.check_output(["docker", "ps", "-q"], text=True).strip():
        raise RuntimeError("桌機已有執行中的容器")
    stop = Event()
    errors = []
    observations = []
    start = monotonic()

    def sample():
        while not stop.is_set():
            available = available_kib(meminfo.read_text())
            observations.append({"seconds": monotonic() - start,
                                 "available_kib": available, "loadavg_1m": os.getloadavg()[0]})
            try:
                require_memory(available)
            except RuntimeError as error:
                errors.append(error)
                subprocess.run(["docker", "kill", name], capture_output=True, timeout=15)
                return
            stop.wait(0.25)

    thread = Thread(target=sample, daemon=True)
    thread.start()
    try:
        yield observations
    finally:
        stop.set()
        thread.join()
        subprocess.run(["docker", "stop", "--time", "1", name], capture_output=True, timeout=15)
        if errors:
            raise errors[0]


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")


@contextmanager
def monitor_gpu(destination):
    samples = destination / "gpu-samples.csv"
    command = [
        "/usr/lib/wsl/lib/nvidia-smi",
        "--query-gpu=timestamp,index,utilization.gpu,memory.used,power.draw,temperature.gpu,clocks.sm,clocks.mem",
        "--format=csv", "--loop-ms=500",
    ]
    with samples.open("w") as raw, (destination / "gpu-sampler.log").open("w") as errors:
        with subprocess.Popen(command, stdout=raw, stderr=errors) as sampler:
            try:
                yield
                if sampler.poll() is not None:
                    raise RuntimeError(f"GPU 取樣程序提早結束，狀態 {sampler.returncode}")
            finally:
                if sampler.poll() is None:
                    sampler.terminate()
                    try:
                        sampler.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        sampler.kill()
    with samples.open() as raw:
        if not next(raw, "").startswith("timestamp,") or not next(raw, "").strip():
            raise RuntimeError("nvidia-smi 未輸出 GPU 樣本")


def execute(step, args, destination):
    destination.mkdir()
    with (destination / "container.log").open("w") as log:
        with monitor(step.name, start_gib=8) as load, monitor_gpu(destination):
            if step.round:
                def pid():
                    return int(subprocess.check_output([
                        "docker", "inspect", "--format", "{{.State.Pid}}", step.name,
                    ], text=True, timeout=10))

                result = measure(args, timeout=300, resolve_pid=pid, stderr=log)
            else:
                subprocess.run(args, stdout=log, stderr=subprocess.STDOUT, check=True, timeout=600)
                raw = json.loads((destination / f"sweep-n{step.n}" / "latency.json").read_text())
                if any(len(raw[key]) != 100 for key in ("end_to_end_ms", "session_ms")):
                    raise RuntimeError("暖機後應各有 100 筆樣本")
                result = {"warmup": 5, "statistics": {key: latency(raw[key])
                          for key in ("end_to_end_ms", "session_ms")}}
        values = [entry["loadavg_1m"] for entry in load]
        result["host_load"] = load_summary(values[0], values, os.getloadavg()[0])
        result["host_samples"] = load
        write_json(destination / "result.json", result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("data", "models", "contexts", "output"):
        parser.add_argument(f"--{key}", required=True, type=lambda path: Path(path).resolve())
    parser.add_argument("--run", action="store_true", help="獲得桌機 GPU 授權後才使用")
    parser.add_argument("--prebuild", action="store_true", help="先建立外部 EPContext")
    parser.add_argument("--n", type=int, choices=COUNTS)
    parser.add_argument("--ep", choices=EPS)
    args = parser.parse_args()

    if args.prebuild:
        jobs = [
            (None, args.output / f"seggpt-i31-desktop-prebuild-n{n}",
             prebuild_command(n, args.models, args.contexts, args.output))
            for n in COUNTS if args.n in (None, n)
        ]
    else:
        jobs = [
            (step, args.output / step.name,
             command(step, args.data, args.models, args.contexts, args.output / step.name))
            for step in plan() if args.n in (None, step.n) and args.ep in (None, step.ep)
        ]

    if not args.run:
        for _, _, command_line in jobs:
            print(shlex.join(command_line))
        return

    args.output.mkdir(parents=True, exist_ok=True)
    args.contexts.mkdir(parents=True, exist_ok=True)
    lock = ROOT / ".cache/i31-desktop.lock"
    lock.parent.mkdir(exist_ok=True)
    with lock.open("w") as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for step, destination, command_line in jobs:
            if step is not None:
                execute(step, command_line, destination)
                continue
            destination.mkdir()
            with (destination / "container.log").open("w") as log:
                with monitor(destination.name, start_gib=18) as load, monitor_gpu(destination):
                    subprocess.run(command_line, stdout=log, stderr=subprocess.STDOUT,
                                   check=True, timeout=1800)
            write_json(destination / "host-samples.json", load)


if __name__ == "__main__":
    main()
