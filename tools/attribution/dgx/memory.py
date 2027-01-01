"""獨立量測多程序 HTTP 服務推論後的記憶體。"""

import argparse
import json
import os
from pathlib import Path
import subprocess

from tools.attribution.dgx import http_load, http_runner, protocol, telemetry


def plan():
    return [(pair, ep, workers, variant) for pair in (1, 2, 3) for ep in ("cuda", "tensorrt")
            for workers in (1, 2, 4) for variant in protocol.rotated(http_runner.WORKER_VERSIONS, pair)]


def rollup(path):
    required = {"Rss", "Pss", "Private_Clean", "Private_Dirty", "Anonymous"}
    values = {}
    for line in path.read_text().splitlines():
        name, _, value = line.partition(":")
        if name in required:
            number, unit = value.split()
            if unit != "kB":
                raise ValueError("smaps_rollup 單位不符")
            values[name] = int(number)
    if missing := required - values.keys():
        raise ValueError(f"smaps_rollup 缺少 {sorted(missing)}")
    return {"rss_kib": values["Rss"], "pss_kib": values["Pss"], "anon_kib": values["Anonymous"],
            "uss_kib": values["Private_Clean"] + values["Private_Dirty"]}


def measure(services, body, cpus):
    children = []
    try:
        for command, address in services:
            children.append(subprocess.Popen(["taskset", "-c", cpus, *command],
                            env={**os.environ, **protocol.RETAIN, "SEGGPT_HTTP_BIND": address}))
        for child, (_, address) in zip(children, services):
            http_runner.wait_ready(child, address)
            if http_load.post(f"http://{address}/infer", body, 120) != 200:
                raise RuntimeError("記憶體量測前的推論失敗")
        workers = [rollup(Path("/proc") / str(child.pid) / "smaps_rollup") for child in children]
        return {"workers": workers, "total": {k: sum(row[k] for row in workers) for k in workers[0]}}
    finally:
        for child in children:
            child.kill()
        for child in children:
            child.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("output", "models", "binaries", "data"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    small = sorted(set(range(os.cpu_count())) - telemetry.big_cores())[:2]
    cpus = ",".join(str(core) for core in range(os.cpu_count()) if core not in small)
    body = http_runner.request(args.data, 1)
    rows = []
    for pair, ep, count, variant in plan():
        services = http_runner.fleet(ep, 1, variant, count, args.models, args.binaries)
        rows.append({"pair": pair, "ep": ep, "n": 1, "variant": variant, "count": count,
                     **measure(services, body, cpus)})
    args.output.write_text(json.dumps(rows) + "\n")


if __name__ == "__main__":
    main()
