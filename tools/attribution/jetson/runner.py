"""執行 Jetson 對照矩陣及記錄同時序遙測。"""

import argparse
from functools import lru_cache
import hashlib
import json
from math import isfinite
import os
from pathlib import Path
import subprocess
import sys
from threading import Event, Thread
from time import monotonic, sleep, time, time_ns

from tools.attribution.cpu_usage import process_tree_ticks
from tools.attribution.jetson.smaps import Sampler
from tools.attribution.jetson.protocol import LONG_SAMPLES, PHASES, pair_count, plan

UTMP = Path("/host/utmp")
EMC = Path("/sys/class/devfreq/bwmgr/cur_freq")
GPU = Path("/sys/class/devfreq/17000000.gpu/cur_freq")
CPU_POLICIES = Path("/sys/devices/system/cpu/cpufreq")
# 共用實驗室機逐程序檢查：他人 CPU 平均超過 0.5 核或有其他使用者登入即標記重跑（#46 審查 M4）。
MAX_OTHER_CORES = 0.5
RETRIES = 3


def complete(mode, exit_code, events):
    events = [event for event in events if event["event"] != "mask"]
    kinds = [event["event"] for event in events]
    count = kinds.count("sample")
    if exit_code or kinds != ["ready", "begin", *(["sample"] * count), "done"]:
        return False
    if mode == "sustain":
        return count > 0 and events[-1]["time"] - events[1]["time"] >= 600
    return count == {"smoke": 1, "cold": 1, "warm": 100, "long": LONG_SAMPLES}[mode]


def long_complete(result):
    """重用長測前先核對筆數及 GC 證據，缺少紀錄不能算作零次 GC。"""
    try:
        events = result["events"]
        if not complete("long", result.get("exit_code", 0), events):
            return False
        python = result["step"][4] == "python"
        previous = 0
        for row in events:
            if row["event"] == "sample":
                if not all(isfinite(row[key]) and row[key] >= 0 for key in PHASES):
                    return False
                if python:
                    (start, prepared), (session, end) = row["inference_windows_s"]
                    if not (previous <= start < prepared <= session < end and isfinite(end)):
                        return False
                    previous = end
            elif python and row["event"] == "done":
                if not isinstance(row["gc_events"], list):
                    return False
                for gc in row["gc_events"]:
                    if not (gc["generation"] in (0, 1, 2) and
                            0 <= gc["start_s"] <= gc["end_s"] and isfinite(gc["end_s"])):
                        return False
        return True
    except (KeyError, IndexError, TypeError, ValueError):
        return False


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


def cpuset(text):
    cpus = set()
    for part in text.split(","):
        low, _, high = part.partition("-")
        low, high = int(low), int(high or low)
        if high < low:
            raise ValueError(f"cpuset 範圍錯誤：{part}")
        cpus.update(range(low, high + 1))
    return cpus


def login_users(raw):
    """glibc utmp（384 bytes／筆）中 USER_PROCESS 的使用者名稱。"""
    users = []
    for offset in range(0, len(raw) - 383, 384):
        if int.from_bytes(raw[offset:offset + 2], "little") == 7:
            users.append(raw[offset + 44:offset + 76].split(b"\0", 1)[0].decode(errors="replace"))
    return users


def read_int(path):
    try:
        return int(path.read_text().split()[0])
    except (OSError, ValueError, IndexError):
        return None


def host_sample(worker):
    fields = next(line.split() for line in Path("/proc/stat").read_text().splitlines()
                  if line.startswith("cpu "))
    busy = sum(int(fields[index]) for index in (1, 2, 3, 6, 7))
    try:
        worker_ticks = process_tree_ticks(Path("/proc"), worker) if worker else None
    except (FileNotFoundError, ProcessLookupError):
        worker_ticks = None
    try:
        users = login_users(UTMP.read_bytes())
    except OSError:
        users = None
    return {"loadavg_1m": os.getloadavg()[0], "host_busy_ticks": busy, "worker_ticks": worker_ticks,
            "users": users, "emc_hz": read_int(EMC), "gpu_hz": read_int(GPU),
            "cpu_policy_khz": {path.name: read_int(path / "scaling_cur_freq")
                               for path in sorted(CPU_POLICIES.glob("policy*"))}}


def host_check(samples, *, ticks_per_second, own_user):
    rates = []
    for first, second in zip(samples, samples[1:]):
        if None in (first.get("worker_ticks"), second.get("worker_ticks")):
            continue
        seconds = second["time"] - first["time"]
        if seconds <= 0:
            continue
        other = ((second["host_busy_ticks"] - first["host_busy_ticks"])
                 - (second["worker_ticks"] - first["worker_ticks"])) / ticks_per_second / seconds
        rates.append(max(other, 0.0))
    users = sorted({user for row in samples for user in (row.get("users") or []) if user != own_user})
    mean = sum(rates) / len(rates) if rates else None
    return {"other_cpu_cores_mean": mean, "other_cpu_cores_max": max(rates) if rates else None,
            "loadavg_1m_max": max(row["loadavg_1m"] for row in samples) if samples else None,
            "other_users": users, "utmp_readable": all(row.get("users") is not None for row in samples),
            "flagged": bool(users) or mean is None or mean > MAX_OTHER_CORES}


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


def telemetry(stop, output, worker=lambda: None, collected=None):
    while not stop.is_set():
        row = {"time": time(), **system_sample(), **host_sample(worker())}
        if collected is not None:
            collected.append(row)
        output.write(json.dumps(row) + "\n")
        output.flush()
        stop.wait(0.5)


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


@lru_cache(maxsize=8)
def engine_digest(path, inode, size, mtime_ns):
    return sha256(path)


def smoke_engine(models, ep, n):
    if ep == "cuda":
        return None
    path = (models / f"engine_n{n}.engine").resolve(strict=True)
    stat = path.stat()
    level = int(os.environ["I46_BUILDER_LEVEL"])
    if not stat.st_size or level not in range(6):
        raise ValueError("engine 或 builder level 無效")
    return dict(sha256=engine_digest(path, stat.st_ino, stat.st_size, stat.st_mtime_ns),
                builder_level=level, builder_level_source="I46_BUILDER_LEVEL")


def execute(step, destination, model, rust, affinity=None, smaps=False):
    ep, n, mode, _, language = step
    destination.mkdir(parents=True, exist_ok=True)
    if not model.is_file():
        result = {"status": "missing_model", "model": model.name, "events": []}
    else:
        command = ([sys.executable, "-m", "tools.attribution.jetson.worker"] if language == "python"
                   else [str(rust), "--i35-worker"])
        env = os.environ.copy()
        env.pop("I46_SMAPS", None)
        if smaps:
            env["I46_SMAPS"] = "1"
        if mode == "smoke":
            env.update(I35_MASK=str(destination / "mask.u8"), I35_PROFILE=str(destination / "ort"))
        actual_mode = "cold" if mode == "smoke" else mode
        with (destination / "signals.jsonl").open("w") as signals, (
            destination / "stderr.log"
        ).open("w") as errors:
            stop = Event()
            pid = {}
            collected = []
            thread = Thread(target=telemetry, args=(stop, signals, lambda: pid.get("worker"), collected))
            thread.start()
            events = []
            sampler = None
            try:
                started = time()
                pin = (lambda: os.sched_setaffinity(0, affinity)) if affinity else None
                with subprocess.Popen([*command, ep, str(n), actual_mode, str(model)],
                                      stdin=subprocess.PIPE if smaps else None,
                                      stdout=subprocess.PIPE, stderr=errors, text=True, env=env,
                                      preexec_fn=pin) as worker:
                    pid["worker"] = worker.pid
                    if smaps:
                        sampler = Sampler(worker.pid)
                    for line in worker.stdout:
                        if line.startswith("I35 "):
                            events.append(json.loads(line[4:]))
                            if sampler:
                                sampler.handle(events[-1], worker.stdin)
                        else:
                            errors.write(line)
                    exit_code = worker.wait()
            finally:
                if sampler:
                    sampler.close()
                stop.set()
                thread.join()
        during = [row for row in collected if row.get("worker_ticks") is not None]
        result = {"status": "complete" if complete(mode, exit_code, events) else "failed",
                  "model": model.name, "started": started, "exit_code": exit_code, "events": events,
                  "affinity": sorted(affinity) if affinity else None,
                  "host_check": host_check(during, ticks_per_second=os.sysconf("SC_CLK_TCK"),
                                           own_user=os.environ.get("SEGGPT_HOST_USER", ""))}
        if sampler:
            result["smaps"] = sampler.result()
            if "error" in result["smaps"]:
                result["status"] = "failed"
    if mode == "smoke":
        result["engine"] = smoke_engine(model.parent, ep, n)
    result["step"] = step
    if mode == "long" and result["status"] == "complete" and not long_complete(result):
        result["status"] = "failed"
    temporary = destination / "result.tmp"
    temporary.write_text(json.dumps(result, ensure_ascii=False) + "\n")
    temporary.replace(destination / "result.json")
    if result["status"] == "complete" and result.get("host_check", {}).get("flagged"):
        return "flagged"
    return result["status"]


def run_step(step, destination, model, rust, affinity=None, smaps=False):
    """被標記（外部負載或他人登入）的程序移到 attempts 後重跑，最多 RETRIES 次；保留最後一次。"""
    for attempt in range(RETRIES + 1):
        if attempt:
            sleep(60)
        status = execute(step, destination, model, rust, affinity, smaps)
        if status != "flagged" or attempt == RETRIES:
            return status
        archive = destination.parent / "attempts" / f"{destination.name}-flagged-{attempt + 1}"
        archive.parent.mkdir(exist_ok=True)
        destination.rename(archive)
    return status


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
    parser.add_argument("--mode", choices=("warm", "cold", "sustain", "long"), action="append")
    parser.add_argument("--warm-pairs", type=pair_count, default=4)
    parser.add_argument("--cold-pairs", type=pair_count, default=6)
    parser.add_argument("--long-pairs", type=pair_count, help="長測對數，預設 2 對")
    diagnostic = parser.add_mutually_exclusive_group()
    diagnostic.add_argument("--smoke", action="store_true")
    diagnostic.add_argument("--smaps", action="store_true", help="獨立量測 idle 與觀測峰值 RSS 分類")
    parser.add_argument("--clocks", type=Path)
    parser.add_argument("--cpuset", type=cpuset, help="兩端 worker 綁定的核心，例如 4-7（核心綁定對照）")
    args = parser.parse_args()

    if "long" in (args.mode or ()):
        steps = plan(args.warm_pairs, args.cold_pairs, args.long_pairs or 2)
    else:
        if args.long_pairs is not None:
            parser.error("--long-pairs 須搭配 --mode long")
        steps = plan(args.warm_pairs, args.cold_pairs)
    if args.smoke:
        steps = [(ep, n, "smoke", 1, language) for ep in ("cuda", "tensorrt")
                 for n in (1, 2, 4, 8) for language in ("python", "rust")]
    args.output.mkdir(parents=True, exist_ok=True)
    failed = False
    try:
        if args.clocks:
            clocks(args.clocks, "on", args.output / "ack-on.txt")
        for ep, n, mode, pair, language in select(steps, args.ep, set(args.n or ()), set(args.mode or ())):
            model = args.models / (f"seggpt_n{n}.onnx" if ep == "cuda" else f"context_n{n}.onnx")
            name = f"{ep}-n{n}-{mode}-{pair}-{language}"
            destination = args.output / name
            done = destination / "result.json"
            if done.is_file():
                previous = json.loads(done.read_text())
                if (previous.get("status") == "complete"
                        and (mode != "smoke" or ("engine" in previous and
                             previous["engine"] == smoke_engine(model.parent, ep, n)))
                        and (mode != "long" or (previous.get("step") == [ep, n, mode, pair, language]
                                               and long_complete(previous)))):
                    if args.smaps != ("smaps" in previous):
                        parser.error("smaps 與基準量測須分開輸出")
                    print(f"{name} skip", flush=True)
                    continue
            status = run_step((ep, n, mode, pair, language), destination, model, args.rust, args.cpuset, args.smaps)
            print(f"{name} {status}", flush=True)
            if status not in ("complete", "flagged"):
                failed = True
        if failed:
            raise SystemExit(1)
    finally:
        if args.clocks:
            clocks(args.clocks, "off", args.output / "ack-off.txt")


if __name__ == "__main__":
    main()
