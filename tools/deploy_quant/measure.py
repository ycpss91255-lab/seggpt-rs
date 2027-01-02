"""量測單一 Linux 程序，工作程序以標記回報推論邊界。"""
import argparse
import json
import os
import selectors
import subprocess
import sys
import time
from pathlib import Path


def rss_bytes(pid):
    pages = Path(f"/proc/{pid}/statm").read_text().split()[1]
    return int(pages) * os.sysconf("SC_PAGE_SIZE")


def process_start(pid):
    # comm 欄位可含空白及括號，從最後一個右括號之後開始解析。
    fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    boot_seconds = int(fields[19]) / os.sysconf("SC_CLK_TCK")
    return time.monotonic() - (time.clock_gettime(time.CLOCK_BOOTTIME) - boot_seconds)


def inference_window(offset, start, end, count):
    return {
        "start_monotonic_seconds": start,
        "end_monotonic_seconds": end,
        "start_unix_seconds": offset + start,
        "end_unix_seconds": offset + end,
        "inferences": count,
        "gpu_timestamp_offset_minutes": 0,
    }


def measure(command, timeout=900, *, resolve_pid=None, sample_gpu=None, stderr=None, snapshot_rss=None):
    start = time.monotonic()
    clock_offset = time.time() - start
    deadline = start + timeout
    peak = 0
    breakdown = {}

    def update_peak(pid):
        nonlocal peak
        current = rss_bytes(pid)
        if current > peak:
            peak = current
            if snapshot_rss:
                breakdown["inference_peak_smaps"] = snapshot_rss(pid)

    buffer = b""
    phase = "IDLE"
    gpu_peak = None
    next_gpu_sample = 0
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr) as child:
        try:
            with selectors.DefaultSelector() as events:
                events.register(child.stdout, selectors.EVENT_READ)
                while phase != "EXIT":
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError(f"等待 {phase} 逾時")
                    if phase == "DONE":
                        update_peak(pid)
                        if sample_gpu and time.monotonic() >= next_gpu_sample:
                            value = sample_gpu()
                            if value is not None:
                                gpu_peak = max(value, gpu_peak or 0)
                            next_gpu_sample = time.monotonic() + 0.05
                    if not events.select(min(0.01, remaining)):
                        continue
                    output = os.read(child.stdout.fileno(), 65536)
                    if not output:
                        raise RuntimeError(f"程序在 {phase} 前結束，狀態 {child.poll()}")
                    buffer += output
                    while b"\n" in buffer:
                        line, buffer = buffer.split(b"\n", 1)
                        if line != phase.encode():
                            print(line.decode(errors="replace"), file=sys.stderr)
                            continue
                        now = time.monotonic()
                        if phase == "IDLE":
                            pid = resolve_pid() if resolve_pid else child.pid
                            launched = process_start(pid) if resolve_pid else start
                            idle = rss_bytes(pid)
                            if snapshot_rss:
                                breakdown["idle_smaps"] = snapshot_rss(pid)
                            gpu_idle = sample_gpu() if sample_gpu else None
                            idle_pause = time.monotonic() - now
                            child.stdin.write(b"RUN\n")
                            child.stdin.flush()
                            phase = "INFER"
                        elif phase == "INFER":
                            infer_start = now
                            phase = "DONE"
                        else:
                            finished = now
                            update_peak(pid)
                            if sample_gpu:
                                value = sample_gpu()
                                if value is not None:
                                    gpu_peak = max(value, gpu_peak or 0)
                            child.stdin.write(b"EXIT\n")
                            child.stdin.flush()
                            phase = "EXIT"
                            break
            status = child.wait(timeout=max(0, deadline - time.monotonic()))
            if status:
                raise subprocess.CalledProcessError(status, command)
        finally:
            if child.poll() is None:
                child.kill()
    return {
        "first_inference_seconds": finished - launched - idle_pause,
        "inference_seconds": finished - infer_start,
        "process_seconds": time.monotonic() - start,
        "idle_rss_bytes": idle,
        "idle_gpu_mib": gpu_idle,
        "inference_peak_gpu_mib": gpu_peak,
        "inference_peak_rss_bytes": peak,
        "inference_window": inference_window(clock_offset, infer_start, finished, 1),
        **breakdown,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--timeout", type=float, default=900)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    print(json.dumps(measure(command, args.timeout), indent=2))
