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
from tools.attribution.dgx.runner import pending, wait_quiet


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


def request(data, n):
    case = json.loads((data / "cases.json").read_text())[0]
    reference = case["refs"][0]
    return http_load.multipart((data / case["target"]).read_bytes(),
                               [(data / reference["image"]).read_bytes()] * n,
                               [(data / reference["mask"]).read_bytes()] * n)


def wait_ready(child):
    for _ in range(600):
        if child.poll() is not None:
            raise RuntimeError("HTTP 服務提前結束")
        try:
            with urlopen(f"http://127.0.0.1:{PORT}/healthz", timeout=1):
                return
        except OSError:
            sleep(0.1)
    raise RuntimeError("HTTP 服務未就緒")


def drive(body, client_cpus, rate, parallel, duration):
    flags = ["--rate", str(rate)] if rate else []
    output = subprocess.check_output(
        ["taskset", "-c", client_cpus, sys.executable, "-m", "tools.attribution.dgx.http_load",
         "--url", f"http://127.0.0.1:{PORT}/infer", "--body", str(body), *flags,
         "--duration", str(duration), "--parallel", str(parallel)], text=True)
    return json.loads(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("output", "models", "binaries", "data"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--duration", type=int, default=60)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    cores = telemetry.big_cores()
    small = sorted(set(range(os.cpu_count())) - cores)[:2]
    client_cpus = ",".join(map(str, small))
    service_cpus = ",".join(str(core) for core in range(os.cpu_count()) if core not in small)
    rates_path = args.output / "http-rates.json"
    rates = json.loads(rates_path.read_text()) if rates_path.is_file() else {}

    with telemetry.Sampler() as sampler:
        def read():
            return (sampler.latest.get("system", {}).get("cpu_busy", 1),
                    sampler.latest.get("gpu", {}).get("utilization_percent", 100))

        def serve(ep, n, language, work):
            body = args.output / f"request-n{n}.bin"
            body.write_bytes(request(args.data, n))
            gate = wait_quiet(read, sleep, 900)
            command = ["taskset", "-c", service_cpus, *service(ep, n, language, args.models, args.binaries)]
            with (args.output / "http-service.log").open("a") as log, subprocess.Popen(
                command, stdout=log, stderr=log, env={**os.environ, "SEGGPT_HTTP_BIND": f"127.0.0.1:{PORT}"}
            ) as child:
                try:
                    wait_ready(child)
                    drive(body, client_cpus, None, 1, 5)
                    work(body, child.pid, gate)
                finally:
                    child.send_signal(signal.SIGTERM if language == "rust" else signal.SIGKILL)

        for pair, ep, n, language in plan():
            key = f"{ep}-n{n}"
            if key not in rates:
                completed = {}
                for side in ("python", "rust"):
                    def pilot(body, _pid, _gate):
                        result = drive(body, client_cpus, None, 1, 15)
                        completed[side] = result["minutes"][0]["completed_per_second"]
                    serve(ep, n, side, pilot)
                rates[key] = {"pilot_per_second": completed, "offered_per_second": shared_rate(completed)}
                rates_path.write_text(json.dumps(rates, indent=2) + "\n")
            cells = {load: args.output / f"http-{key}-{load}-p{pair}-{language}" for load in LOADS}
            waiting = {load: path for load, path in cells.items() if pending(path)}
            if not waiting:
                continue

            def measure(body, pid, gate):
                for load, path in waiting.items():
                    path.mkdir()
                    sampler.record(path)
                    sampler.worker = pid
                    rate = rates[key]["offered_per_second"] if load == "open4" else None
                    try:
                        result = drive(body, client_cpus, rate, LOADS[load], args.duration)
                    finally:
                        sampler.finish()
                    result.update(status="complete", gate=gate, rate=rate, parallel=LOADS[load],
                                  cell={"suite": "http", "ep": ep, "n": n, "load": load,
                                        "pair": pair, "language": language})
                    (path / "result.json").write_text(json.dumps(result) + "\n")
                    print(f"{time():.0f} {path.name} complete", flush=True)

            serve(ep, n, language, measure)


if __name__ == "__main__":
    main()
