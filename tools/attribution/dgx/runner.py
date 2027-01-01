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


def command(cell, models, rust, cores=(), *, importtime=False):
    if cell.language == "rust":
        entry = [str(rust), "--i35-worker"]
    else:
        entry = [sys.executable]
        if importtime:
            entry.extend(["-X", "importtime"])
        if cell.variant in protocol.ISOLATED:
            # -I 忽略 PYTHONPATH，-S 略過 site。只補回工作區與套件目錄。
            paths = [str(Path(__file__).resolve().parents[3])]
            paths.extend(p for p in os.getenv("PYTHONPATH", "").split(os.pathsep) if p and p not in paths)
            paths.extend(p for p in sys.path if p.endswith(("site-packages", "dist-packages")))
            entry.extend(["-I", "-S", "-c", f"import sys; sys.path.extend({paths!r}); "
                          f"sys.dont_write_bytecode={sys.dont_write_bytecode!r}; "
                          "from tools.attribution.dgx.worker import main; main()"])
        else:
            entry.extend(["-m", "tools.attribution.dgx.worker"])
    if protocol.pinned(cell):
        entry = ["taskset", "-c", ",".join(map(str, cores)), *entry]
    return [*entry, cell.ep, str(cell.n), cell.mode, str(model_path(cell, models))]


def import_diagnostics(output, models, rust, cores):
    for cell in protocol.plan("startup"):
        if cell.language != "python" or cell.pair != 1 or cell.ep != "cuda":
            continue
        result = subprocess.run(command(cell, models, rust, cores, importtime=True),
                                env={**os.environ, **protocol.environment(cell)}, check=True,
                                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        directory = output / f"imports-{cell.variant}"
        directory.mkdir(exist_ok=True)
        (directory / "importtime.log").write_text("".join(
            line for line in result.stderr.splitlines(True) if line.startswith("import time:")))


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


def library_cache(paths):
    """啟動前各共用函式庫在檔案快取中的頁數合計。"""
    pages = [residency(path) for path in paths if path.is_file()]
    return {"files": len(pages), "resident": sum(page[0] for page in pages), "total": sum(page[1] for page in pages)}


def audited_libraries(destination, cell):
    """取用同一 EP 與語言在稽核時載入的函式庫清單。"""
    for path in destination.parent.glob(f"audit-{cell.ep}-n1-cold-p*-{cell.language}/result.json"):
        return [Path(name) for name in json.loads(path.read_text()).get("shared_objects", ())]
    return []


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
    if cell.suite == "startup":
        result["library_cache_pages"] = library_cache(audited_libraries(destination, cell))
    sampler.record(destination)
    errors = (destination / "stderr.log").open("w")
    try:
        result["started"] = time()
        with subprocess.Popen(command(cell, models, rust, sorted(telemetry.big_cores())), stdout=subprocess.PIPE, stderr=errors,
                              text=True, env=env) as worker:
            sampler.worker = worker.pid
            for line in worker.stdout:
                if not line.startswith("I35 "):
                    errors.write(line)
                    continue
                event = json.loads(line[4:])
                result["events"].append(event)
                if cell.suite == "audit" and event["event"] == "ready":
                    maps = Path(f"/proc/{worker.pid}/maps").read_text()
                    result["libraries"] = audit.libraries(worker.pid)
                    result["build_ids"] = {Path(name).name: audit.build_id(name) for name in audit.mapped(maps)}
                    result["shared_objects"] = audit.shared_objects(maps)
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
    parser.add_argument("suites", nargs="+", choices=protocol.SUITES)
    parser.add_argument("--importtime", action="store_true", help="只收集啟動變體的匯入診斷")
    parser.add_argument("--only", help="只執行名稱包含此字串的格")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    if args.importtime:
        if args.suites != ["startup"]:
            parser.error("--importtime 只適用於 startup")
        import_diagnostics(args.output, args.models, args.rust, sorted(telemetry.big_cores()))
        return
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
