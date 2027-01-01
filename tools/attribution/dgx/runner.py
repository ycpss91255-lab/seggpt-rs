"""在 DGX Spark 的量測容器內依序執行對照矩陣，可中斷後續跑。"""

import argparse
import ctypes
import json
import mmap
import os
from pathlib import Path
import subprocess
import sys
from time import sleep, time

from tools.attribution.dgx import audit, protocol, telemetry
from tools.attribution.jetson.runner import complete


def model_path(cell, models):
    return models / (f"context_n{cell.n}.onnx" if cell.ep == "tensorrt" else f"seggpt_n{cell.n}.onnx")


def command(cell, models, rust):
    entry = ([str(rust), "--i35-worker"] if cell.language == "rust"
             else [sys.executable, "-m", "tools.attribution.dgx.worker"])
    return [*entry, cell.ep, str(cell.n), cell.mode, str(model_path(cell, models))]


def pending(destination):
    result = destination / "result.json"
    if result.is_file() and json.loads(result.read_text())["status"] == "complete":
        return False
    if destination.exists():
        attempt = 1
        while (archive := destination.with_name(f"{destination.name}.attempt-{attempt}")).exists():
            attempt += 1
        destination.rename(archive)
    return True


def wait_quiet(read, pause, attempts):
    """整機 CPU 忙碌低於 5% 且 GPU 閒置才開始新的一格。"""
    for waited in range(attempts):
        busy, gpu = read()
        if busy < 0.05 and gpu == 0:
            return {"cpu_busy": busy, "gpu_percent": gpu, "waited": waited}
        pause(1)
    raise RuntimeError("等待逾時，機器仍有其他負載")


def residency(path):
    """以 mincore 讀取檔案快取駐留頁數，不改變快取內容。"""
    page = os.sysconf("SC_PAGE_SIZE")
    with path.open("rb") as stream:
        length = os.fstat(stream.fileno()).st_size
        pages = (length + page - 1) // page
        with mmap.mmap(stream.fileno(), length, access=mmap.ACCESS_COPY) as mapping:
            anchor = ctypes.c_char.from_buffer(mapping)
            vector = (ctypes.c_ubyte * pages)()
            libc = ctypes.CDLL(None, use_errno=True)
            libc.mincore.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_ubyte)]
            status = libc.mincore(ctypes.addressof(anchor), length, vector)
            del anchor
            if status:
                raise OSError(ctypes.get_errno(), "mincore 失敗")
            return sum(value & 1 for value in vector), pages


def execute(cell, destination, models, rust, sampler):
    destination.mkdir(parents=True)
    model = model_path(cell, models)
    files = [model]
    if cell.ep == "tensorrt":
        files.append(models / f"engine_n{cell.n}.engine")
    env = {**os.environ, **protocol.environment(cell)}
    if cell.suite == "audit":
        env.update(I48_AUDIT="1", I35_PROFILE=str(destination / "ort"), I35_MASK=str(destination / "mask.u8"))

    def read():
        row = sampler.latest.get("system", {}), sampler.latest.get("gpu", {})
        return row[0].get("cpu_busy", 1), row[1].get("utilization_percent", 100)

    result = {"cell": cell._asdict(), "gate": wait_quiet(read, sleep, 900),
              "environment": protocol.environment(cell),
              "file_cache_pages": {path.name: residency(path) for path in files}, "events": []}
    sampler.record(destination)
    errors = (destination / "stderr.log").open("w")
    try:
        result["started"] = time()
        with subprocess.Popen(command(cell, models, rust), stdout=subprocess.PIPE, stderr=errors,
                              text=True, env=env) as worker:
            sampler.worker = worker.pid
            for line in worker.stdout:
                if not line.startswith("I35 "):
                    errors.write(line)
                    continue
                event = json.loads(line[4:])
                result["events"].append(event)
                if cell.suite == "audit" and event["event"] == "ready":
                    result["libraries"] = audit.libraries(worker.pid)
            result["exit_code"] = worker.wait()
    finally:
        sampler.finish()
        errors.close()
    done = result["exit_code"] == 0 and (
        sum(event["event"] == "sample" for event in result["events"]) == 30
        if cell.mode == "diagnostic" else complete(cell.mode, 0, result["events"]))
    result["status"] = "complete" if done else "failed"
    temporary = destination / "result.tmp"
    temporary.write_text(json.dumps(result, ensure_ascii=False) + "\n")
    temporary.replace(destination / "result.json")
    return result["status"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("models", type=Path)
    parser.add_argument("rust", type=Path)
    parser.add_argument("suites", nargs="+", choices=("timing", "sustain", "ablation", "faults", "audit", "cpu"))
    parser.add_argument("--only", help="只執行名稱包含此字串的格")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "machine.json").write_text(json.dumps({"big_cores": sorted(telemetry.big_cores())}) + "\n")
    failed = 0
    with telemetry.Sampler() as sampler:
        for suite in args.suites:
            for cell in protocol.plan(suite):
                destination = args.output / cell.name
                if (args.only and args.only not in cell.name) or not pending(destination):
                    continue
                status = execute(cell, destination, args.models, args.rust, sampler)
                failed += status != "complete"
                print(f"{time():.0f} {cell.name} {status}", flush=True)
    sys.exit(bool(failed))


if __name__ == "__main__":
    main()
