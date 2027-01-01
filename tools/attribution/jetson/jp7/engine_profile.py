"""以同一份 TensorRT engine 取得計時、逐層 profile 及計時窗內時脈。"""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic

from tools.attribution.jetson.context import engine
from tools.attribution.jetson.runner import sha256


TRT = "/usr/src/tensorrt/bin/trtexec"
TIMING = ["--warmUp=0", "--duration=0", "--iterations=10", "--dumpProfile", "--separateProfileRun"]
DEVFREQ = Path("/sys/class/devfreq")


def parse(lines, samples):
    start = end = seconds = iterations = median = None
    for timestamp, line in lines:
        if "Starting inference" in line:
            if start is not None:
                break
            start = timestamp
        if start is None:
            continue
        trace = re.search(r"Timing trace has (\d+) queries over ([\d.]+) s", line)
        if trace:
            iterations, seconds = int(trace[1]), float(trace[2])
            end = timestamp
        compute = re.search(r"GPU Compute Time:.*?median\s*=\s*([\d.]+) ms", line)
        if compute:
            median = float(compute[1])
            break
    if not all((iterations, seconds, median)) or end <= start:
        raise ValueError("缺少有效 trtexec 計時窗或 GPU compute 統計")
    # 暖機設為零。首尾訊息各可能含額外開銷，僅留兩種對齊方式的交集。
    lo, hi = max(start, end - seconds), min(end, start + seconds)
    clocks = [row for row in samples if lo < row[0] < hi and all(row[1:])]
    if not clocks:
        raise ValueError("計時窗內缺少 GPU／EMC 時脈")
    return dict(iterations=iterations, gpu_compute_median_ms=median, trace_seconds=seconds,
                window_s=[lo, hi], clock_columns=["elapsed_s", "gpu_hz", "emc_hz"], clocks=clocks)


def measure(cmd, log):
    lines, samples = [], []
    stop = Event()
    origin = monotonic()

    def sample():
        while not stop.is_set():
            try:
                gpu, emc = (int((DEVFREQ / device / "cur_freq").read_text())
                            for device in ("17000000.gpu", "bwmgr"))
                samples.append((monotonic() - origin, gpu, emc))
            except (OSError, ValueError):
                pass
            stop.wait(0.1)

    with log.open("w") as stream, subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) as process:
        thread = Thread(target=sample)
        thread.start()
        try:
            for line in process.stdout:
                lines.append((monotonic() - origin, line))
                stream.write(line)
            if process.wait():
                raise subprocess.CalledProcessError(process.returncode, cmd)
        finally:
            stop.set()
            thread.join()
    return parse(lines, samples)


def complete(out, signature):
    try:
        result = json.loads((out / "result.json").read_text())
        if signature[0] == "cached":
            if result["sha256"] != signature[1]:
                return False
        elif (result["build_seconds"] < 0 or result["builder"] != signature[0]
              or result["builder_level"] != 3 or result["workspace_gib"] != 2):
            return False
        return (result["signature"] == signature and result["iterations"] > 0
                and result["gpu_compute_median_ms"] > 0 and bool(result["clocks"])
                and len(result["sha256"]) == 64 and (out / "timing.log").stat().st_size > 0
                and bool(json.loads((out / "profile.json").read_text())))
    except (OSError, ValueError, KeyError, TypeError):
        return False


def profile(source, out, signature, **metadata):
    marker = out / "result.json"
    marker.unlink(missing_ok=True)
    layers = out / "profile.json"
    layers.unlink(missing_ok=True)
    digest = sha256(source)
    cmd = [TRT, f"--loadEngine={source}", *TIMING, f"--exportProfile={layers}"]
    data = measure(cmd, out / "timing.log")
    if not json.loads(layers.read_text()) or sha256(source) != digest:
        raise ValueError("逐層 profile 為空或量測期間 engine 改變")
    temp = out / "result.tmp"
    temp.write_text(json.dumps(dict(signature=signature, sha256=digest, **data, **metadata), indent=2) + "\n")
    temp.replace(marker)


def cached(link, out):
    source = link.resolve(strict=True)
    out.mkdir(parents=True, exist_ok=True)
    signature = ["cached", sha256(source), *TIMING]
    if not complete(out, signature):
        profile(source, out, signature)


def build_trial(model, out, method):
    out.mkdir(parents=True, exist_ok=True)
    signature = [method, sha256(model), 3, 2, *TIMING]
    log = out / "build.log"
    if complete(out, signature) and log.is_file() and log.stat().st_size:
        return
    (out / "result.json").unlink(missing_ok=True)
    with TemporaryDirectory(dir=out) as tmp:
        directory = Path(tmp)
        if method == "ort":
            cmd = [sys.executable, "-m", "tools.attribution.jetson.context", "1", str(directory),
                   str(directory / "wrapped"), "--build", str(model), "--builder-level", "3",
                   "--workspace-gib", "2"]
        else:
            cmd = [TRT, f"--onnx={model}", "--builderOptimizationLevel=3", "--noTF32",
                   "--memPoolSize=workspace:2048M", "--skipInference",
                   f"--saveEngine={directory / 'trial.engine'}"]
        with log.open("w") as stream:
            start = monotonic()
            subprocess.run(cmd, stdout=stream, stderr=subprocess.STDOUT, check=True)
            elapsed = monotonic() - start
        profile(engine(directory), out, signature, builder=method, builder_level=3,
                workspace_gib=2, build_seconds=elapsed)


def workspace_trial(model, out, gib):
    out.mkdir(parents=True, exist_ok=True)
    marker = out / "exit"
    log = out / "build.log"
    seconds = out / "seconds"
    signature = out / "signature"
    spec = json.dumps([sha256(model), 8, 3, gib])
    if (marker.is_file() and marker.read_text().strip() == "0"
            and signature.is_file() and signature.read_text() == spec
            and seconds.is_file() and seconds.stat().st_size and log.is_file() and log.stat().st_size):
        return
    marker.unlink(missing_ok=True)
    signature.write_text(spec)
    with TemporaryDirectory(dir=out) as tmp, log.open("w") as stream:
        cmd = [sys.executable, "-m", "tools.attribution.jetson.context", "8", tmp,
               str(Path(tmp) / "wrapped"), "--build", str(model), "--builder-level", "3",
               "--workspace-gib", str(gib)]
        start = monotonic()
        try:
            subprocess.run(cmd, stdout=stream, stderr=subprocess.STDOUT, check=True)
            engine(Path(tmp))
        except subprocess.CalledProcessError as error:
            marker.write_text(f"{error.returncode}\n")
            raise
        finally:
            seconds.write_text(f"{monotonic() - start}\n")
    marker.write_text("0\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--workspace", type=int, choices=(3, 4))
    mode.add_argument("--builder", choices=("ort", "trtexec"))
    args = parser.parse_args()
    if args.workspace:
        workspace_trial(Path("/ws/output/onnx/seggpt_n8.onnx"), args.output, args.workspace)
        return
    if args.builder:
        build_trial(Path("/ws/output/onnx/seggpt_n1.onnx"), args.output, args.builder)
        return
    cached(Path("/ws/cache/models/engine_n1.engine"), args.output)


if __name__ == "__main__":
    main()
