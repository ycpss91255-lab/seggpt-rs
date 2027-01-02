"""彙整 Jetson 原始事件、程序間差異與同期遙測。"""

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
import json
from math import sqrt
from pathlib import Path
import re
from statistics import mean, median, stdev

from rust.jetson.deployment_summary import (
    clock_and_fan, during, parse_tegrastats, statistics, summarize_thermals,
)
from tools.attribution.jetson.protocol import PHASES, latencies, plan
from tools.attribution.jetson.runner import host_reading, long_complete, select


# Student t 雙尾 95% 臨界值，索引為自由度。
T95 = (None, 12.706205, 4.302653, 3.182446, 2.776445, 2.570582,
       2.446912, 2.364624, 2.306004, 2.262157, 2.228139,
       2.200985, 2.178813, 2.160369, 2.144787, 2.131450,
       2.119905, 2.109816, 2.100922, 2.093024, 2.085963,
       2.079614, 2.073873, 2.068658, 2.063899, 2.059539,
       2.055529, 2.051831, 2.048407, 2.045230, 2.042272)


def critical_value(df):
    if df < len(T95):
        return T95[df]
    # 大自由度採 Cornish-Fisher 展開。
    z = 1.95996398454
    return (z + (z**3 + z) / (4 * df)
            + (5*z**5 + 16*z**3 + 3*z) / (96 * df**2)
            + (3*z**7 + 19*z**5 + 17*z**3 - 15*z) / (384 * df**3))


def interval(values):
    average = mean(values) if values else None
    bounds = None
    if len(values) >= 2:
        margin = critical_value(len(values) - 1) * stdev(values) / sqrt(len(values))
        bounds = [average - margin, average + margin]
    return {"count": len(values), "mean": average, "ci95": bounds}


def sensor(item):
    stamp = datetime.fromtimestamp(item["time"], timezone.utc).strftime("%m-%d-%Y %H:%M:%S")
    raw = item["tegrastats"]
    reading = parse_tegrastats(f"{stamp} {raw}")
    reading["time"] = item["time"]
    reading["power_w"] = {rail: float(value) / 1000
                          for rail, value in re.findall(r"\b([A-Z][A-Z0-9_]*)\s+(\d+(?:\.\d+)?)mW/", raw)}
    reading["mem_available_kib"] = item.get("mem_available_kib")
    reading["cooling_state"] = {reading["type"]: reading["state"] for reading in item.get("cooling", {}).values()}
    return reading


def clock_evidence(ack, samples):
    cpu = [int(value) / 1000 for value in re.findall(r"^cpu\d+:.*?CurrentFreq=(\d+)", ack, re.M)]
    snapshot = {"cpu": mean(cpu) if cpu else None}
    for domain in ("gpu", "emc"):
        match = re.search(rf"^{domain.upper()} .*?CurrentFreq=(\d+)", ack, re.M)
        snapshot[domain] = int(match[1]) / 1e6 if match else None
    return {
        "ack_current_mhz": snapshot,
        "tegrastats_samples": {
            domain: sum(domain in reading["frequency_mhz"] for reading in samples)
            for domain in snapshot
        },
        "tegrastats_total": len(samples),
    }


def host_lines(raw, name):
    for directory, source in ((raw, "raw"), (raw.parent, "parent")):
        path = directory / name
        if path.is_file():
            return source, path.read_text().splitlines()
    return "missing", []


def clock_rows(lines):
    for line in lines:
        fields = line.split("\t")
        if len(fields) != 4:
            continue
        try:
            stamp = float(fields[0])
        except ValueError:
            continue
        yield stamp, [*fields[1:3], *fields[3].split()]


def host_clocks(rows, start, end):
    # matrix.sh 只寫 policy 的 glob 順序，無法由欄位推回實際核心編號。
    columns = [[], []]
    for stamp, values in rows:
        if start <= stamp < end:
            while len(columns) < len(values):
                columns.append([])
            for column, value in zip(columns, values):
                if value.isdecimal() and int(value) > 0:
                    column.append(int(value))
    if not any(columns):
        return None

    def distribution(values):
        if not values:
            return None
        return {"p50": median(values), "min": min(values), "counts": dict(sorted(Counter(values).items()))}

    return {"gpu_hz": distribution(columns[0]), "emc_hz": distribution(columns[1]),
            "cpu_policy_khz": [distribution(values) for values in columns[2:]]}


def align_telemetry(local, host, start, end):
    readings = [sensor(raw) for raw in host if start - 1 <= raw["time"] <= end + 1]
    for item in local:
        readings.append(sensor({"tegrastats": "", **item}))
    return sorted(readings, key=lambda row: row["time"])


def energy(samples, start, end, count):
    samples = [sample for sample in samples if sample["power_w"]]
    work = defaultdict(float)
    coverage = defaultdict(float)
    peaks = defaultdict(float)
    rails = ("VIN_SYS_5V0", "VDD_GPU_SOC", "VDD_CPU_CV")
    for index, point in enumerate(samples[:-1]):
        following = samples[index + 1]
        dt = max(0, min(end, following["time"], point["time"] + 1.0) - max(start, point["time"]))
        if not dt:
            continue
        powers = point["power_w"].copy()
        if all(rail in powers for rail in rails):
            powers["module_three_rail"] = sum(powers[rail] for rail in rails)
        for rail, watts in powers.items():
            work[rail] += watts * dt
            coverage[rail] += dt
            peaks[rail] = max(peaks[rail], watts)
    result = {
        rail: {
            "average_w": joules / coverage[rail],
            "peak_w": peaks[rail],
            "coverage_seconds": coverage[rail],
            "coverage_fraction": coverage[rail] / (end - start),
            "joules_per_inference": joules / count,
        }
        for rail, joules in work.items()
    }
    for rail in ("module_three_rail", "VDD_CPU_CV"):
        result.setdefault(rail, {"status": "unavailable", "joules_per_inference": None})
    return result


def inference_clocks(samples):
    """逐筆推論前後的 CPU 核心頻率與 EMC；舊資料沒有這些欄位時回傳 None。"""
    def stats(values):
        values = sorted(values)
        if not values:
            return None
        middle = len(values) // 2
        p50 = values[middle] if len(values) % 2 else (values[middle - 1] + values[middle]) / 2
        return {"p50": round(p50, 3), "min": values[0], "max": values[-1], "count": len(values)}

    if not any("pre_cpu_khz" in row for row in samples):
        return None
    pick = lambda key, scale: [row[key] / scale for row in samples if row.get(key) is not None]
    return {"pre_cpu_mhz": stats(pick("pre_cpu_khz", 1000)), "post_cpu_mhz": stats(pick("post_cpu_khz", 1000)),
            "emc_mhz": stats(pick("pre_emc_hz", 1e6)),
            "cores": sorted({row["pre_cpu"] for row in samples if row.get("pre_cpu") is not None})}


def gc_overlap(samples, events):
    """以半開區間相交計數，同筆推論遇到多次 GC 仍只算一筆。"""
    overlaps = 0
    by_generation = {"0": 0, "1": 0, "2": 0}
    for sample in samples:
        hits = {str(event["generation"]) for event in events
                if any(max(start, event["start_s"]) < min(end, event["end_s"])
                       for start, end in sample["inference_windows_s"])}
        if hits:
            overlaps += 1
            for generation in hits:
                by_generation[generation] += 1
    return {"events": len(events), "overlap_samples": overlaps, "overlap_by_generation": by_generation}


def summarize(result, telemetry, clocks=()):
    if result["status"] != "complete":
        return {"status": result["status"], "exit_code": result.get("exit_code"),
                **({"smaps": result["smaps"]} if "smaps" in result else {})}
    mode = result["step"][2]
    if mode == "long" and not long_complete(result):
        return {"status": "failed", "reason": "長測筆數或時間紀錄不完整"}
    events = result["events"]
    markers = {row["event"]: row for row in events if row["event"] != "sample"}
    samples = [row for row in events if row["event"] == "sample"]
    ready, begin, finish = (markers[event] for event in ("ready", "begin", "done"))
    window = [(begin["time"], finish["time"])]
    active = [point for point in telemetry if during(point, window)]
    summary = {
        "status": "complete",
        "inferences": len(samples),
        "seconds": finish["time"] - begin["time"],
        "latency_ms": latencies(samples, long_run=mode == "long"),
        "ready_ms": 1000 * (ready["time"] - result["started"]),
        "idle_rss_kib": ready.get("VmRSS"),
        "peak_rss_kib": finish.get("VmHWM"),
        "min_mem_available_kib": min((point["mem_available_kib"] for point in active
                                      if point["mem_available_kib"] is not None), default=None),
        "power": energy(telemetry, begin["time"], finish["time"], len(samples)),
        "temperatures_c": summarize_thermals(telemetry, window),
        "clocks": {**clock_and_fan(telemetry, telemetry, window),
                   "host": host_clocks(clocks, begin["time"], finish["time"])},
        "inference_clocks": inference_clocks(samples),
        "host_check": result.get("host_check"),
        "affinity": result.get("affinity"),
        "ready_info": {key: ready.get(key) for key in ("ort_build_info", "numpy", "opencv", "pillow", "rustc",
                                                        "cv2_threads", "affinity", "controls", "parity")},
    }
    if "smaps" in result:
        summary["smaps"] = result["smaps"]
    if mode == "long" and result["step"][4] == "python":
        summary["gc"] = gc_overlap(samples, finish["gc_events"])
    if mode == "cold":
        summary["first_ms"] = sum(samples[0][phase] for phase in PHASES)
        summary["startup_to_first_ms"] = 1000 * (samples[0]["time"] - result["started"])
    if mode == "sustain":
        summary["drift"] = {}
        for label, lo, hi in (("first", begin["time"], begin["time"] + 120),
                              ("last", finish["time"] - 120, finish["time"])):
            subset = [row for row in samples if lo <= row["time"] <= hi]
            summary["drift"][label] = {
                "latency_ms": latencies(subset) if subset else None,
                "temperatures_c": summarize_thermals(telemetry, [(lo, hi)]),
                "clocks": clock_and_fan(telemetry, telemetry, [(lo, hi)]),
            }
    return summary


def aggregate_warm(processes):
    pooled = [sample for samples in processes for sample in samples]
    summaries = [latencies(samples) for samples in processes]
    percentiles = latencies(pooled)
    return {
        "samples": len(pooled),
        "processes": len(processes),
        "pooled_ms": percentiles,
        "process_intervals_ms": {
            phase: {p: interval([run[phase][p] for run in summaries]) for p in values}
            for phase, values in percentiles.items()
        },
    }


def paired(runs):
    groups = defaultdict(dict)
    metrics = ("ready_ms", "first_ms", "startup_to_first_ms", "idle_rss_kib", "peak_rss_kib")
    for (ep, n, mode, pair, language), row in runs.items():
        groups[ep, n, mode].setdefault(pair, {})[language] = row
    results = {}
    for (ep, n, mode), pairs in groups.items():
        differences = defaultdict(list)
        for pair in pairs.values():
            python = pair.get("python", {})
            rust = pair.get("rust", {})
            if python.get("status") != "complete" or rust.get("status") != "complete":
                continue
            for metric in metrics:
                if python.get(metric) is not None and rust.get(metric) is not None:
                    differences[metric].append(rust[metric] - python[metric])
            for stage in ("idle", "peak"):
                left = python.get("smaps", {}).get(stage, {})
                right = rust.get("smaps", {}).get(stage, {})
                for key in ("rss_kib", "anonymous_kib", "file_kib", "other_kib", "gpu_kib"):
                    if left.get(key) is not None and right.get(key) is not None:
                        differences[f"smaps.{stage}.{key}"].append(right[key] - left[key])
            for phase, values in python["latency_ms"].items():
                for metric, value in values.items():
                    differences[f"{phase}.{metric}"].append(rust["latency_ms"][phase][metric] - value)
        results[f"{ep}-n{n}-{mode}"] = {key: interval(values) for key, values in differences.items()}
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("raw", type=Path)
    args = parser.parse_args()
    runs = {}
    warm_samples = defaultdict(list)
    tegra_source, lines = host_lines(args.raw, "host-tegrastats.tsv")
    host = [item for line in lines if (item := host_reading(line))]
    clock_source, lines = host_lines(args.raw, "host-clocks.tsv")
    clocks = list(clock_rows(lines))
    # 舊資料沿用 4／6，續跑中的奇數尾對也要列出下一對。
    counts = {"warm": 4, "cold": 6, "long": 0}
    for directory in args.raw.glob("*-n*-*-*-*"):
        match = re.fullmatch(r"(?:cuda|tensorrt)-n[1248]-(warm|cold|long)-([0-9]+)-(?:rust|python)", directory.name)
        if match:
            mode, number = match.groups()
            pair = int(number)
            counts[mode] = max(counts[mode], pair + pair % 2)
    # JP7 保存完整的 runner 參數，避免把未排程的模式與對數列為 pending。
    inputs = args.raw.parent / "inputs.txt"
    modes = groups = None
    if inputs.is_file():
        lines = inputs.read_text().splitlines()
        groups = next((set(line.split()[1:]) for line in lines if line.startswith("groups ")), None)
        command = next((line.split()[1:] for line in lines
                        if line.startswith("runner ")), [])
        options = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
        options.add_argument("--mode", action="append")
        options.add_argument("--warm-pairs", type=int, default=counts["warm"])
        options.add_argument("--cold-pairs", type=int, default=counts["cold"])
        options.add_argument("--long-pairs", type=int)
        config, _ = options.parse_known_args(command)
        modes = config.mode
        counts.update(warm=config.warm_pairs, cold=config.cold_pairs)
        if "long" in (modes or ()):
            counts["long"] = config.long_pairs or 2
    for step in select(plan(counts["warm"], counts["cold"], counts["long"] or None), modes=modes):
        ep, n, mode, pair, language = step
        if groups is not None and f"{ep}:{n}" not in groups:
            continue
        directory = args.raw / f"{ep}-n{n}-{mode}-{pair}-{language}"
        result_path = directory / "result.json"
        telemetry_path = directory / "signals.jsonl"
        if result_path.is_file():
            result = json.loads(result_path.read_text())
            samples = [json.loads(line) for line in telemetry_path.read_text().splitlines()
                       if line.strip()] if telemetry_path.is_file() else []
            if result["status"] == "complete":
                if mode == "warm":
                    warm_samples[f"{ep}-n{n}-{language}"].append(
                        [row for row in result["events"] if row["event"] == "sample"]
                    )
                samples = align_telemetry(samples, host, result["started"], result["events"][-1]["time"])
            runs[step] = summarize(result, samples, clocks)
        else:
            runs[step] = {"status": "pending"}
    ack = args.raw / "ack-on.txt"
    evidence = clock_evidence(ack.read_text() if ack.is_file() else "", [sensor(row) for row in host])
    evidence["sources"] = {"tegrastats": tegra_source, "clocks": clock_source}
    if tegra_source == "missing":
        evidence["tegrastats_total"] = None
        evidence["tegrastats_samples"] = dict.fromkeys(evidence["tegrastats_samples"])
    print(json.dumps({"runs": [{"step": step, **data} for step, data in runs.items()],
                      "clock_evidence": evidence,
                      "warm": {key: aggregate_warm(group) for key, group in warm_samples.items()},
                      "paired_rust_minus_python": paired(runs)}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
