"""以 host network 對照 Python 與 Rust HTTP 服務的吞吐量與延遲。"""

import argparse
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
from time import sleep, time
from urllib.request import urlopen

from tools.attribution.dgx import http_load, telemetry
from tools.attribution.dgx.protocol import RETAIN, rotated
from tools.attribution.dgx.runner import pending, wait_quiet


WORKER_VERSIONS = ("baseline", "optimized", "rust")
PARSER_VERSIONS = ("optimized", "split", "rust")
CORE_VERSIONS = ("split-mixed", "split-big", "rust-mixed", "rust-big")
PORT = 18888
LOADS = {"closed1": 1, "closed4": 4, "open4": 4}


def plan():
    services = []
    for pair in (1, 2, 3):
        for ep in ("cuda", "tensorrt"):
            for n in (1, 2):
                languages = ("python", "rust") if pair % 2 else ("rust", "python")
                services += [(pair, ep, n, language) for language in languages]
    return services


def worker_plan(parser=False):
    counts = (1, 2) if parser else (2, 4)
    versions = PARSER_VERSIONS if parser else WORKER_VERSIONS
    return [(pair, ep, workers, variant) for pair in (1, 2, 3) for ep in ("cuda", "tensorrt") for workers in counts
            for variant in rotated(versions, pair)]


def shared_rate(completed):
    """兩端使用同一到達率，取較慢一端飽和吞吐量的 80%。"""
    slower = min(completed.values())
    if slower <= 0:
        raise ValueError("兩端都須在試跑中完成請求")
    return round(slower * 0.8, 3)


def service(ep, n, language, models, binaries):
    context = ep == "tensorrt"
    if language == "rust":
        provider = ["--tensorrt-context"] if context else ["--ep", ep]
        return [str(binaries / "seggpt-http"), *provider, str(models), "instance", str(n)]
    model = models / f"instance_n{n}{'_ctx' if context else ''}.onnx"
    return [sys.executable, "-m", "tools.attribution.dgx.http_service",
            "--model", str(model), "--ep", ep, "--n", str(n), "--port", str(PORT)]


def fleet(ep, n, variant, workers, models, binaries):
    """每個 worker 都是獨立程序與 session，各自監聽一個埠。"""
    variant = variant.removesuffix("-mixed").removesuffix("-big")
    rows = []
    for index in range(workers):
        command = service(ep, n, "rust" if variant == "rust" else "python", models, binaries)
        if variant != "rust":
            command[command.index("--port") + 1] = str(PORT + index)
        if variant in ("optimized", "split"):
            command.append("--optimized")
        if variant == "split":
            command.append("--split-multipart")
        rows.append((command, f"127.0.0.1:{PORT + index}"))
    return rows


def request(data, n):
    case = json.loads((data / "cases.json").read_text())[0]
    reference = case["refs"][0]
    return http_load.multipart((data / case["target"]).read_bytes(),
                               [(data / reference["image"]).read_bytes()] * n,
                               [(data / reference["mask"]).read_bytes()] * n)


def wait_ready(child, address):
    for _ in range(600):
        if child.poll() is not None:
            raise RuntimeError("HTTP 服務提前結束")
        try:
            with urlopen(f"http://{address}/healthz", timeout=1):
                return
        except OSError:
            sleep(0.1)
    raise RuntimeError("HTTP 服務未就緒")


def drive(body, client_cpus, rate, parallel, duration, addresses):
    flags = ["--rate", str(rate)] if rate else []
    output = subprocess.check_output(
        ["taskset", "-c", client_cpus, sys.executable, "-m", "tools.attribution.dgx.http_load",
         "--url", *(f"http://{address}/infer" for address in addresses), "--body", str(body), *flags,
         "--duration", str(duration), "--parallel", str(parallel)], text=True)
    return json.loads(output)


def response_metrics(status, body, reference, first):
    import hashlib
    from math import prod

    row = dict(status=status, ok=False, shape=None, class_id=None, mask_length=None,
               mask_sha256=None, true_fraction=None, different_pixels=None)
    try:
        data = json.loads(body)
    except (ValueError, UnicodeError):
        return row, reference
    if not isinstance(data, dict):
        return row, reference
    shape, classes, mask = (data.get(key) for key in ("shape", "class_id", "mask"))
    if isinstance(shape, list) and len(shape) == 3 and all(type(x) is int and x > 0 for x in shape):
        row["shape"] = shape
    if isinstance(classes, list) and all(type(x) is int for x in classes):
        row["class_id"] = classes
    if not isinstance(mask, list) or not all(type(x) is bool for x in mask):
        return row, reference
    pixels = bytes(mask)
    ones = pixels.count(1)
    row.update(mask_length=len(pixels), mask_sha256=hashlib.sha256(pixels).hexdigest(),
               true_fraction=ones / len(pixels) if pixels else None)
    valid = (status == 200 and row["shape"] and prod(shape) == len(pixels) and shape[0] == 1
             and row["class_id"] == [0] and 0 < ones < len(pixels)
             and "inference_latency_ms" in data and "gpu_mem_mb" in data)
    if first and valid:
        reference = (shape, classes, pixels)
    if reference is not None:
        expected_shape, expected_classes, expected = reference
        row["different_pixels"] = (sum(a != b for a, b in zip(expected, pixels))
                                   + abs(len(expected) - len(pixels)))
        row["ok"] = bool(valid and shape == expected_shape and classes == expected_classes
                         and row["different_pixels"] == 0)
    return row, reference


def verify(args, cpus):
    from http.client import HTTPException

    rows = []
    for ep in ("cuda", "tensorrt"):
        for n in (1, 2):
            body = request(args.data, n)
            reference = None
            for variant in ("baseline", "optimized", "split", "rust"):
                (command, address), = fleet(ep, n, variant, 1, args.models, args.binaries)
                child = subprocess.Popen(["taskset", "-c", cpus, *command],
                                         env={**os.environ, "SEGGPT_HTTP_BIND": address})
                try:
                    try:
                        wait_ready(child, address)
                        ready = True
                    except RuntimeError:
                        ready = False
                    for attempt in (1, 2):
                        status, payload = None, b""
                        if ready:
                            try:
                                status, payload = http_load.post_response(f"http://{address}/infer", body, 120)
                            except (OSError, HTTPException):
                                pass
                        metrics, reference = response_metrics(status, payload, reference,
                                                              variant == "baseline" and attempt == 1)
                        rows.append(dict(ep=ep, n=n, variant=variant, attempt=attempt, **metrics))
                finally:
                    child.kill()
                    child.wait()
    (args.output / "http-verify.json").write_text(json.dumps(rows, indent=1) + "\n")
    if not all(row["ok"] for row in rows):
        raise SystemExit(1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("output", "models", "binaries", "data"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--duration", type=int, default=60)
    plans = parser.add_mutually_exclusive_group()
    plans.add_argument("--cores", action="store_true", help="比較混合核心與只用大核的 HTTP 服務")
    plans.add_argument("--verify", action="store_true", help="只檢查完整回應與遮罩一致性")
    plans.add_argument("--parser", action="store_true", help="比較 multipart 解析器與 Rust 服務")
    plans.add_argument("--workers", action="store_true", help="改跑 2／4 個 worker 程序的三版本對照")
    args = parser.parse_args()
    controlled = args.workers or args.parser or args.cores
    args.output.mkdir(parents=True, exist_ok=True)
    cores = telemetry.big_cores()
    small = sorted(set(range(os.cpu_count())) - cores)[:2]
    client_cpus = ",".join(map(str, small))
    service_cpus = ",".join(str(core) for core in range(os.cpu_count()) if core not in small)
    if args.verify:
        return verify(args, service_cpus)
    rates_path = args.output / "http-rates.json"
    rates = json.loads(rates_path.read_text()) if rates_path.is_file() else {}

    with telemetry.Sampler() as sampler:
        def read():
            return (sampler.latest.get("system", {}).get("cpu_busy", 1),
                    sampler.latest.get("gpu", {}).get("utilization_percent", 100))

        def serve(n, services, work, variant):
            cpus = ",".join(map(str, sorted(cores))) if variant.endswith("-big") else service_cpus
            body = args.output / f"request-n{n}.bin"
            body.write_bytes(request(args.data, n))
            gate = wait_quiet(read, sleep, 900)
            addresses = [address for _, address in services]
            children = []
            with (args.output / "http-service.log").open("a") as log:
                try:
                    for command, address in services:
                        children.append(subprocess.Popen(
                            ["taskset", "-c", cpus, *command], stdout=log, stderr=log,
                            env={**os.environ, **(RETAIN if controlled else {}), "SEGGPT_HTTP_BIND": address}))
                    for child, address in zip(children, addresses):
                        wait_ready(child, address)

                    def load(rate, parallel, duration):
                        return drive(body, client_cpus, rate, parallel, duration, addresses)

                    load(None, len(services), 5)
                    return work(load, children[0].pid, gate)
                finally:
                    for child in children:
                        child.send_signal(signal.SIGTERM if "seggpt-http" in child.args[3] else signal.SIGKILL)
                    for child in children:
                        child.wait()

        if args.cores:
            suite = "http-cores"
            groups = [(pair, "tensorrt", 1, variant, 2, "cores-tensorrt-n1-w2",
                       fleet("tensorrt", 1, variant, 2, args.models, args.binaries), CORE_VERSIONS)
                      for pair in (1, 2, 3) for variant in rotated(CORE_VERSIONS, pair)]
        elif controlled:
            suite = "http-parser" if args.parser else "http-workers"
            versions = PARSER_VERSIONS if args.parser else WORKER_VERSIONS
            rate_prefix = "parser-" if args.parser else ""
            groups = [(pair, ep, 1, variant, workers, f"{rate_prefix}{ep}-n1-w{workers}", fleet(
                ep, 1, variant, workers, args.models, args.binaries), versions)
                for pair, ep, workers, variant in worker_plan(args.parser)]
        else:
            suite = "http"
            groups = [(pair, ep, n, language, 1, f"{ep}-n{n}", fleet(
                ep, n, language, 1, args.models, args.binaries), ("python", "rust"))
                for pair, ep, n, language in plan()]

        for pair, ep, n, side, workers, key, services, sides in groups:
            if key not in rates:
                def pilot(load, _pid, _gate):
                    return load(None, workers, 15)["minutes"][0]["completed_per_second"]

                completed = {name: serve(n, fleet(ep, n, name, workers, args.models, args.binaries), pilot, name)
                             for name in sides}
                rates[key] = {"pilot_per_second": completed, "offered_per_second": shared_rate(completed)}
                rates_path.write_text(json.dumps(rates, indent=2) + "\n")
            loads = {f"w{workers}-closed": workers, f"w{workers}-open": 4 * workers} if controlled else LOADS
            prefix = f"{suite}-{ep}-n{n}"
            waiting = {load: path for load in loads
                       if pending(path := args.output / f"{prefix}-{load}-p{pair}-{side}")}
            if not waiting:
                continue

            def measure(load, pid, gate):
                for name, path in waiting.items():
                    path.mkdir()
                    sampler.record(path)
                    sampler.worker = pid
                    rate = rates[key]["offered_per_second"] if "open" in name else None
                    try:
                        result = load(rate, loads[name], args.duration)
                    finally:
                        sampler.finish()
                    cell = {"suite": suite, "ep": ep, "n": n, "load": name,
                            "pair": pair, "language": "rust" if side.startswith("rust") else "python"}
                    if controlled:
                        cell["variant"] = side
                    result.update(status="complete", gate=gate, rate=rate, parallel=loads[name], cell=cell)
                    (path / "result.json").write_text(json.dumps(result) + "\n")
                    print(f"{time():.0f} {path.name} complete", flush=True)

            serve(n, services, measure, side)


if __name__ == "__main__":
    main()
