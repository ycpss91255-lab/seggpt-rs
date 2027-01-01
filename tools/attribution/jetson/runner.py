"""執行 Jetson 對照矩陣及記錄同時序遙測。"""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from threading import Event, Thread
from time import monotonic, sleep, time, time_ns

from tools.attribution.jetson.protocol import plan


def complete(mode, exit_code, events):
    events = [event for event in events if event["event"] != "mask"]
    kinds = [event["event"] for event in events]
    count = kinds.count("sample")
    if exit_code or kinds != ["ready", "begin", *(["sample"] * count), "done"]:
        return False
    if mode == "sustain":
        return count > 0 and events[-1]["time"] - events[1]["time"] >= 600
    return count == {"smoke": 1, "cold": 1, "warm": 100}[mode]


def fresh_ack(request_time, ack_time, pending):
    return ack_time >= request_time and not pending


def clocks(directory, state, audit):
    request = directory / f"request-{state}"
    ack = directory / f"ack-{state}"
    if request.exists():
        raise RuntimeError(f"時脈請求 {state} 尚未處理")
    requested = time_ns()
    request.touch(exist_ok=False)
    deadline = monotonic() + 90
    while monotonic() < deadline:
        if ack.exists() and fresh_ack(requested, ack.stat().st_mtime_ns, request.exists()):
            audit.write_text(ack.read_text())
            return
        sleep(0.25)
    raise RuntimeError(f"未收到新的 ack-{state}")


def system_sample():
    available = next(line.split()[1] for line in Path("/proc/meminfo").read_text().splitlines()
                     if line.startswith("MemAvailable:"))
    cooling = {}
    for path in Path("/sys/class/thermal").glob("cooling_device*"):
        try:
            cooling[path.name] = {
                "type": (path / "type").read_text().strip(),
                "state": int((path / "cur_state").read_text()),
            }
        except OSError:
            continue
    return {"mem_available_kib": int(available), "cooling": cooling}


def host_reading(line):
    stamp, separator, reading = line.partition("\t")
    if separator and "RAM " in reading:
        return {"time": float(stamp), "tegrastats": reading.strip()}
    return None


def telemetry(stop, output):
    while not stop.is_set():
        output.write(json.dumps({"time": time(), **system_sample()}) + "\n")
        output.flush()
        stop.wait(0.5)


def execute(step, destination, model, rust):
    ep, n, mode, _, language = step
    destination.mkdir(parents=True, exist_ok=True)
    if not model.is_file():
        result = {"status": "missing_model", "model": model.name, "events": []}
    else:
        command = ([sys.executable, "-m", "tools.attribution.jetson.worker"] if language == "python"
                   else [str(rust), "--i35-worker"])
        env = os.environ.copy()
        if mode == "smoke":
            env.update(I35_MASK=str(destination / "mask.u8"), I35_PROFILE=str(destination / "ort"))
        actual_mode = "cold" if mode == "smoke" else mode
        with (destination / "signals.jsonl").open("w") as signals, (
            destination / "stderr.log"
        ).open("w") as errors:
            stop = Event()
            thread = Thread(target=telemetry, args=(stop, signals))
            thread.start()
            events = []
            try:
                started = time()
                with subprocess.Popen([*command, ep, str(n), actual_mode, str(model)],
                                      stdout=subprocess.PIPE, stderr=errors, text=True, env=env) as worker:
                    for line in worker.stdout:
                        if line.startswith("I35 "):
                            events.append(json.loads(line[4:]))
                        else:
                            errors.write(line)
                    exit_code = worker.wait()
            finally:
                stop.set()
                thread.join()
        result = {"status": "complete" if complete(mode, exit_code, events) else "failed",
                  "model": model.name, "started": started, "exit_code": exit_code, "events": events}
    result["step"] = step
    temporary = destination / "result.tmp"
    temporary.write_text(json.dumps(result, ensure_ascii=False) + "\n")
    temporary.replace(destination / "result.json")
    return result["status"]


def select(steps, ep=None, ns=None, modes=None):
    return [step for step in steps
            if (ep is None or step[0] == ep) and (not ns or step[1] in ns)
            and (not modes or step[2] in modes)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("models", type=Path)
    parser.add_argument("rust", type=Path)
    parser.add_argument("--ep", choices=("cuda", "tensorrt"))
    parser.add_argument("--n", type=int, choices=(1, 2, 4, 8), action="append")
    parser.add_argument("--mode", choices=("warm", "cold", "sustain"), action="append")
    parser.add_argument("--smoke", action="store_true")
    parser.add_argument("--clocks", type=Path)
    args = parser.parse_args()

    steps = plan()
    if args.smoke:
        steps = [(ep, n, "smoke", 1, language) for ep in ("cuda", "tensorrt")
                 for n in (1, 2, 4, 8) for language in ("python", "rust")]
    args.output.mkdir(parents=True, exist_ok=True)
    try:
        if args.clocks:
            clocks(args.clocks, "on", args.output / "ack-on.txt")
        for ep, n, mode, pair, language in select(steps, args.ep, set(args.n or ()), set(args.mode or ())):
            model = args.models / (f"seggpt_n{n}.onnx" if ep == "cuda" else f"context_n{n}.onnx")
            name = f"{ep}-n{n}-{mode}-{pair}-{language}"
            status = execute((ep, n, mode, pair, language), args.output / name, model, args.rust)
            print(f"{name} {status}", flush=True)
    finally:
        if args.clocks:
            clocks(args.clocks, "off", args.output / "ack-off.txt")


if __name__ == "__main__":
    main()
