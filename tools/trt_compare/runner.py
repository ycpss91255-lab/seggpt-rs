"""在 Jetson 主機以標準函式庫執行各格 trtexec，並同步記錄板上訊號。"""

import argparse
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
import fcntl
import json
import os
from pathlib import Path
import subprocess
from threading import Thread
from time import sleep, time

from tools.trt_compare.protocol import IMAGES, arguments, engine_name, rounds


TIMEOUT_SECONDS = 3600
# 一組兩格的預估秒數，只用來告知共用者何時結束。
EXPECTED_SECONDS = {"build": 1800, "diagnose": 1800, "limited": 1800,
                    "latency": 1200, "sustain": 1400,
                    "tf32build": 300, "tf32latency": 300}


@dataclass
class Config:
    onnx: Path
    engine: Path
    raw: Path
    lock: Path
    owner: Path
    docker: str = "docker"
    telemetry: tuple = ("tegrastats", "--interval", "500")
    settle_seconds: float = 1
    yield_seconds: float = 5


def read(path):
    try:
        return Path(path).read_text().strip()
    except OSError:
        return None


def meminfo():
    rows = (line.split() for line in (read("/proc/meminfo") or "").splitlines())
    wanted = {"MemTotal:", "MemFree:", "MemAvailable:", "Cached:", "SwapFree:"}
    return {row[0][:-1]: int(row[1]) for row in rows if row[0] in wanted}


def environment():
    try:
        mode = subprocess.run(["nvpmodel", "-q"], capture_output=True, text=True).stdout.strip()
    except OSError:
        mode = None
    cpufreq = sorted(Path("/sys/devices/system/cpu/cpufreq").glob("policy*"))
    devfreq = Path("/sys/class/devfreq")
    return {
        "time": time(),
        "nvpmodel": mode,
        "governors": {
            **{path.name: read(path / "scaling_governor") for path in cpufreq},
            **{path.name: read(path / "governor") for path in devfreq.glob("*.gpu")},
        },
        "load": os.getloadavg(),
        "meminfo_kib": meminfo(),
    }


def record_signals(stream, path):
    gpu = next(Path("/sys/class/devfreq").glob("*.gpu/cur_freq"), None)
    cooling = {device: read(device / "type")
               for device in Path("/sys/class/thermal").glob("cooling_device*")}
    with path.open("w") as output:
        for line in stream:
            frequency = read(gpu) if gpu else None
            output.write(json.dumps({
                "time": time(), "tegrastats": line.strip(),
                "gpu_hz": int(frequency) if frequency else None,
                "cooling": {kind: read(device / "cur_state") for device, kind in cooling.items()},
                "mem_available_kib": meminfo().get("MemAvailable"),
            }) + "\n")


@contextmanager
def telemetry(config, path):
    process = subprocess.Popen(config.telemetry, stdout=subprocess.PIPE, text=True)
    thread = Thread(target=record_signals, args=(process.stdout, path))
    thread.start()
    try:
        sleep(config.settle_seconds)
        yield
        sleep(config.settle_seconds)
    finally:
        process.terminate()
        process.wait()
        thread.join()
        process.stdout.close()


@contextmanager
def measurement_lock(config, expected_seconds):
    with config.lock.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        now = datetime.now().astimezone()
        end = now + timedelta(seconds=expected_seconds)
        config.owner.write_text(f"issue=47 start={now.isoformat(timespec='seconds')} "
                                f"expected_end={end.isoformat(timespec='seconds')}\n")
        try:
            yield
        finally:
            config.owner.unlink(missing_ok=True)


def execute(config, name, command, log):
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    def copy():
        with log.open("w") as output:
            for line in process.stdout:
                output.write(f"{time():.3f}\t{line.rstrip()}\n")

    thread = Thread(target=copy)
    thread.start()
    try:
        code = process.wait(TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        subprocess.run([config.docker, "kill", name])
        process.wait()
        code = "timeout"
    thread.join()
    process.stdout.close()
    return code


def built_engine_bytes(path, step, code, started):
    """只計入本格成功建出的檔案，避免把先前留下的 engine 當成結果。"""
    if step[0] not in ("build", "tf32build") or code != 0 or not path.is_file():
        return None
    stat = path.stat()
    return stat.st_size if stat.st_mtime > started else None


def image_id(config, image):
    return subprocess.run([config.docker, "image", "inspect", "--format", "{{.Id}}", image],
                          check=True, capture_output=True, text=True).stdout.strip()


def run_cell(config, step):
    kind, n, repeat, version = step
    cell = config.raw / f"{kind}-n{n}-r{repeat}-{version}"
    if (cell / "result.json").is_file():
        return
    cell.mkdir(parents=True, exist_ok=True)
    args = arguments(step)
    name = f"i47-{cell.name}"
    command = [config.docker, "run", "--rm", "--name", name, "--network", "none",
               "--device", "nvidia.com/gpu=all", "-v", f"{config.onnx}:/onnx:ro",
               "-v", f"{config.engine}:/engine", "-v", f"{cell}:/cell",
               "--entrypoint", "trtexec", IMAGES[version], *args]
    before = environment()
    with telemetry(config, cell / "signals.jsonl"):
        started = time()
        code = execute(config, name, command, cell / "trtexec.log")
        finished = time()
    engine = config.engine / engine_name(step)
    result = {
        "step": step, "image": IMAGES[version],
        "image_id": image_id(config, IMAGES[version]), "arguments": args,
        "status": "complete" if code == 0 else "failed", "exit_code": code,
        "started": started, "finished": finished, "before": before, "after": environment(),
        "engine_bytes": built_engine_bytes(engine, step, code, started),
    }
    partial = cell / "result.json.partial"
    partial.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    partial.rename(cell / "result.json")
    print(f"{cell.name} {result['status']} {finished - started:.1f}s", flush=True)


def run_round(config, steps, expected_seconds):
    with measurement_lock(config, expected_seconds):
        for step in steps:
            run_cell(config, step)


def run_all(config, groups, expected_seconds):
    """flock 不保證先到先得，輪與輪之間要停一下，等候中的共用者才拿得到鎖。"""
    for index, steps in enumerate(groups):
        if index:
            sleep(config.yield_seconds)
        run_round(config, steps, expected_seconds)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", choices=EXPECTED_SECONDS)
    parser.add_argument("--workspace", type=Path, required=True, help="Jetson 工作區根目錄")
    parser.add_argument("--onnx", type=Path, required=True, help="含 seggpt_n{N}.onnx 的目錄")
    parser.add_argument("--prompts", type=int, nargs="+", default=[1, 2, 4, 8])
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()
    root = args.workspace.resolve()
    config = Config(onnx=args.onnx.resolve(), engine=root / "i47/engine", raw=root / "i47/raw",
                    lock=root / "cache/measure.lock", owner=root / "cache/measure.owner")
    config.engine.mkdir(parents=True, exist_ok=True)
    run_all(config, rounds(args.kind, args.prompts, args.repeats), EXPECTED_SECONDS[args.kind])


if __name__ == "__main__":
    main()
