"""彙整 TensorRT 10 與 11 的建置、延遲、功耗與記憶體。"""

import argparse
from collections import defaultdict
import json
from pathlib import Path
import re

from rust.jetson.deployment_summary import (
    during, parse_tegrastats, statistics, summarize_latency, summarize_power,
)


DRIFT_SECONDS = 120


def number(pattern, text):
    match = re.search(pattern, text)
    return float(match[1]) if match else None


def build_metrics(log):
    return {
        "build_seconds": number(r"Engine built in ([\d.]+) sec", log),
        "engine_mib": number(r"Created engine with size: ([\d.]+) MiB", log) or None,
        "peak_cpu_mib": number(r"memory allocators: CPU (\d+) MiB", log),
        "peak_gpu_mib": number(r"memory allocators: CPU \d+ MiB, GPU (\d+) MiB", log),
        "errors": [line.split("\t", 1)[-1] for line in log.splitlines()
                   if re.search(r"\[E\]|Could not find any implementation", line)],
    }


def trace_window(log):
    """trtexec 在計時結束後才印出筆數與總秒數，往回推得起點。"""
    match = re.search(r"(?m)^([\d.]+)\t.*Timing trace has (\d+) queries over ([\d.]+) s", log)
    if not match:
        return None
    end = float(match[1])
    return end - float(match[3]), end, int(match[2])


def telemetry_metrics(samples, start, end, count):
    readings = [{**parse_tegrastats(sample["tegrastats"]), "time": sample["time"],
                 "gpu_mhz": sample["gpu_hz"] / 1e6 if sample["gpu_hz"] else None}
                for sample in samples]
    window = [(start, end)]
    active = [reading for reading in readings if during(reading, window)]
    power = summarize_power(readings, window, count)
    ram = [int(match[1]) for sample in samples
           if (match := re.search(r"\bRAM (\d+)/", sample["tegrastats"]))]
    overcurrent = [sum(map(int, re.findall(r"oc\d+_event_cnt (\d+)", sample["tegrastats"])))
                   for sample in samples]
    module = power["module_estimate"]
    return {
        "module_w": module["average_w"] if module else None,
        "module_peak_w": module["peak_w"] if module else None,
        "rails_w": {rail: power[rail]["average_w"] for rail in
                    ("VDD_GPU_SOC", "VDD_CPU_CV", "VIN_SYS_5V0") if power[rail]},
        "joules_per_inference": power["module_joules_per_inference"],
        "gpu_mhz": statistics([row["gpu_mhz"] for row in active if row["gpu_mhz"]]),
        "cpu_mhz": statistics([row["frequency_mhz"]["cpu"] for row in active
                               if "cpu" in row["frequency_mhz"]]),
        "tj_c": statistics([row["temperature_c"]["tj"] for row in active
                            if row["temperature_c"].get("tj") is not None]),
        "ram_peak_mib": max(ram, default=None),
        "ram_increase_mib": max(ram) - ram[0] if ram else None,
        "overcurrent_events": max(overcurrent) - overcurrent[0] if overcurrent else None,
        "throttle_alerts": sorted({name for sample in samples
                                   for name, state in sample["cooling"].items()
                                   if name and "throttle-alert" in name and state not in (None, "0")}),
    }


def drift(times):
    begin, finish = times[0]["startComputeMs"], times[-1]["startComputeMs"]
    span = 1000 * DRIFT_SECONDS
    return {
        "first": summarize_latency([row["latencyMs"] for row in times
                                    if row["startComputeMs"] < begin + span]),
        "last": summarize_latency([row["latencyMs"] for row in times
                                   if row["startComputeMs"] > finish - span]),
    }


def summarize_cell(directory):
    result = json.loads((directory / "result.json").read_text())
    kind = result["step"][0]
    log = (directory / "trtexec.log").read_text()
    samples = [json.loads(line) for line in (directory / "signals.jsonl").read_text().splitlines()]
    cell = {key: result.get(key) for key in ("status", "exit_code", "engine_bytes", "before", "after")}
    if kind in ("build", "diagnose", "limited", "tf32build"):
        cell.update(build_metrics(log))
        window = result["started"], result["finished"], None
        times = []
    else:
        cell["device_memory_mib"] = number(r"device memory size: ([\d.]+) MiB", log)
        window = trace_window(log)
        path = directory / "times.json"
        times = json.loads(path.read_text()) if path.is_file() else []
    if window:
        cell["telemetry"] = telemetry_metrics(samples, *window)
    if times:
        cell["latency_ms"] = summarize_latency([row["latencyMs"] for row in times])
        if kind == "sustain":
            cell["drift"] = drift(times)
    return result["step"], cell, times


def average(cells, *keys):
    values = []
    for value in cells:
        for key in keys:
            value = value.get(key) if value else None
        if value is not None:
            values.append(value)
    return statistics(values)


def summarize_group(rows):
    cells = [cell for cell, _ in rows]
    complete = [cell for cell in cells if cell["status"] == "complete"]
    times = [row for cell, samples in rows if cell["status"] == "complete" for row in samples]
    group = {"runs": len(cells), "succeeded": len(complete)}
    for name, path in {
        "build_seconds": ("build_seconds",), "engine_mib": ("engine_mib",),
        "peak_cpu_mib": ("peak_cpu_mib",), "peak_gpu_mib": ("peak_gpu_mib",),
        "device_memory_mib": ("device_memory_mib",),
        "module_w": ("telemetry", "module_w"),
        "joules_per_inference": ("telemetry", "joules_per_inference"),
        "ram_peak_mib": ("telemetry", "ram_peak_mib"),
        "ram_increase_mib": ("telemetry", "ram_increase_mib"),
        "gpu_mhz": ("telemetry", "gpu_mhz", "average"),
        "tj_max_c": ("telemetry", "tj_c", "max"),
    }.items():
        if (value := average(complete, *path)) is not None:
            group[name] = value
    if times:
        group["samples"] = len(times)
        group["latency_ms"] = summarize_latency([row["latencyMs"] for row in times])
        group["compute_ms"] = summarize_latency([row["computeMs"] for row in times])
        group["run_p50_ms"] = [cell["latency_ms"]["p50_ms"] for cell in complete]
    return group


def change(old, new):
    return 100 * (new / old - 1) if old and new else None


def compare(groups):
    results = {}
    for name, old in groups.items():
        if not name.endswith("-trt10"):
            continue
        base = name.removesuffix("-trt10")
        new = groups.get(f"{base}-trt11")
        if not new:
            continue
        row = {}
        if "latency_ms" in old and "latency_ms" in new:
            for metric in ("p50", "p90", "p99"):
                row[f"latency_{metric}_percent"] = change(
                    old["latency_ms"][f"{metric}_ms"], new["latency_ms"][f"{metric}_ms"])
            row["compute_p50_percent"] = change(
                old["compute_ms"]["p50_ms"], new["compute_ms"]["p50_ms"])
        for metric in ("build_seconds", "engine_mib", "peak_cpu_mib", "peak_gpu_mib",
                       "ram_increase_mib", "module_w", "joules_per_inference"):
            if metric in old and metric in new:
                row[f"{metric}_percent"] = change(old[metric]["average"], new[metric]["average"])
        results[base] = row
    return results


def summarize(raw):
    cells, grouped = {}, defaultdict(list)
    for path in sorted(raw.glob("*/result.json")):
        (kind, n, _, version), cell, times = summarize_cell(path.parent)
        cells[path.parent.name] = cell
        grouped[f"{kind}-n{n}-{version}"].append((cell, times))
    groups = {name: summarize_group(rows) for name, rows in grouped.items()}
    return {"groups": groups, "trt11_vs_trt10": compare(groups), "cells": cells}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("raw", type=Path)
    print(json.dumps(summarize(parser.parse_args().raw), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
