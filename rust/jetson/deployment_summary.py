"""從 Orin 原始採樣與推論資料產生落地評估。"""

import argparse
from collections import defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from statistics import mean


RAILS = ("VIN_SYS_5V0", "VDD_GPU_SOC", "VDD_CPU_CV")
TEMPERATURES = ("cpu", "gpu", "soc0", "soc1", "soc2", "tj", "cv0", "cv1", "cv2")
INTERVAL_SECONDS = 0.5


def parse_tegrastats(line):
    stamp = datetime.strptime(line[:19], "%m-%d-%Y %H:%M:%S").replace(tzinfo=timezone.utc)
    power = {}
    for rail in RAILS:
        if match := re.search(rf"\b{rail}\s+(\d+)mW/", line):
            power[rail] = int(match[1]) / 1000
    temps = {name: float(value) for name, value in re.findall(r"(\w+)@(-?\d+(?:\.\d+)?)C", line)}
    freq = {}
    if match := re.search(r"\bCPU \[([^\]]+)\]", line):
        clocks = [float(value) for value in re.findall(r"%@(\d+)", match[1])]
        if clocks:
            freq["cpu"] = mean(clocks)
    for key, field in (("gpu", "GR3D_FREQ"), ("emc", "EMC_FREQ")):
        if match := re.search(rf"\b{field}\s+\d+%@([\d]+|\[[\d, ]+\])", line):
            freq[key] = mean(map(float, re.findall(r"\d+", match[1])))
    return {
        "time": stamp.timestamp(), "power_w": power,
        "temperature_c": {name: value if value > -200 else None for name, value in temps.items()},
        "frequency_mhz": freq,
    }


def percentile(values, q):
    index = (len(values) - 1) * q
    start = int(index)
    stop = min(start + 1, len(values) - 1)
    return values[start] + (values[stop] - values[start]) * (index - start)


def summarize_latency(samples):
    values = sorted(samples)
    if not values or values[0] <= 0:
        raise ValueError("延遲樣本必須為正數")
    return {
        "count": len(values),
        "min_ms": values[0],
        "p50_ms": percentile(values, 0.50),
        "p90_ms": percentile(values, 0.90),
        "p99_ms": percentile(values, 0.99),
        "max_ms": values[-1],
        "inferences_per_second": 1000 * len(values) / sum(values),
    }


def summarize_power(samples, windows, inference_count):
    joules = defaultdict(float)
    covered = defaultdict(float)
    peaks = defaultdict(float)
    for index, sample in enumerate(samples):
        lo = sample["time"]
        hi = samples[index + 1]["time"] if index + 1 < len(samples) else lo + INTERVAL_SECONDS
        hi = min(hi, lo + 2 * INTERVAL_SECONDS)
        overlap = sum(max(0, min(hi, end) - max(lo, start)) for start, end in windows)
        if overlap:
            power = sample["power_w"]
            if all(rail in power for rail in RAILS):
                power = {**power, "module_estimate": sum(power[rail] for rail in RAILS)}
            for name, watts in power.items():
                joules[name] += watts * overlap
                covered[name] += overlap
                peaks[name] = max(peaks[name], watts)
    result = {
        rail: {"average_w": joules[rail] / covered[rail], "peak_w": peaks[rail],
               "coverage_seconds": covered[rail]} if covered[rail] else None
        for rail in (*RAILS, "module_estimate")
    }
    for name, rail in (("vin_sys_5v0", RAILS[0]), ("module", "module_estimate")):
        result[f"{name}_joules_per_inference"] = (
            joules[rail] / inference_count if inference_count and covered[rail] else None
        )
    return result


def during(sample, windows):
    return any(start <= sample["time"] < end for start, end in windows)


def statistics(values):
    return {"average": mean(values), "min": min(values), "max": max(values)} if values else None


def summarize_thermals(samples, windows, fallback=()):
    result = {}
    for name in TEMPERATURES:
        valid = [sample for sample in samples if sample["temperature_c"].get(name) is not None]
        if not valid:
            valid = [sample for sample in fallback if sample["temperature_c"].get(name) is not None]
        values = [sample["temperature_c"][name] for sample in valid if during(sample, windows)]
        if not valid:
            result[name] = {"status": "offline" if name.startswith("cv") else "unavailable"}
        else:
            result[name] = {
                "start": valid[0]["temperature_c"][name],
                "average": mean(values) if values else None,
                "max": max(values) if values else None,
            }
    return result


def read_tegrastats(path):
    samples = []
    last_stamp = None
    offset = 0
    for line in path.read_text().splitlines():
        if not re.match(r"\d\d-\d\d-\d{4} \d\d:\d\d:\d\d", line):
            continue
        sample = parse_tegrastats(line)
        stamp = sample["time"]
        offset = offset + INTERVAL_SECONDS if stamp == last_stamp else 0
        sample["time"] += offset
        samples.append(sample)
        last_stamp = stamp
    return samples


def observed_samples(path, start, end):
    if path is None or not path.is_file():
        return []
    records = [json.loads(line) for line in path.read_text().splitlines(keepends=True)
               if line.endswith("\n") and line.strip()]
    return [item for item in records if start <= item["time"] <= end]


def clock_and_fan(samples, sensors, windows):
    fields = {
        "cpu_mhz": (item["frequency_mhz"].get("cpu") for item in samples),
        "gpu_mhz": (item["frequency_mhz"].get("gpu") for item in samples),
        "emc_mhz": (item["frequency_mhz"].get("emc") for item in samples),
    }
    result = {
        name: statistics([value for item, value in zip(samples, series)
                          if value is not None and during(item, windows)])
        for name, series in fields.items()
    }
    scope = [item for item in sensors if during(item, windows)]
    for name in ("cpu_mhz", "gpu_mhz", "emc_mhz", "fan_pwm_percent", "fan_rpm"):
        values = []
        for item in scope:
            value = item.get(name)
            if isinstance(value, list) and value:
                values.append(mean(value))
            elif isinstance(value, (int, float)) and value > 0:
                values.append(value)
        if values:
            result[name] = statistics(values)
        else:
            result.setdefault(name, None)
    cooling = defaultdict(list)
    for item in scope:
        for name, state in item.get("cooling_state", {}).items():
            if "throttle" in name or name.startswith(("cpufreq-", "devfreq-")):
                cooling[name].append(state)
    result["cooling_state_max"] = {name: max(values) for name, values in cooling.items()}
    result["throttle_alert_observed"] = (
        any(max(values) > 0 for name, values in cooling.items() if "throttle" in name)
        if any("throttle" in name for name in cooling) else None
    )
    return result


def system_memory(path, windows):
    fields = defaultdict(list)
    if path.is_file():
        for line in path.read_text().splitlines():
            stamp, _, readings = line.partition(" ")
            if during({"time": float(stamp)}, windows):
                for name, amount in re.findall(r"(\w+):(\d+)KiB", readings):
                    fields[name].append(int(amount) / 1024)
    return {name: statistics(fields[name]) for name in ("MemFree", "MemAvailable", "Cached")}


def latency_trend(blocks, start, end, span=120):
    span = min(span, (end - start) / 2)
    intervals = {"first": (start, start + span), "last": (end - span, end)}
    trend = {}
    for label, (lo, hi) in intervals.items():
        values = [value for block in blocks if lo <= block["end"] <= hi
                  for value in block["end_to_end_ms"]]
        trend[label] = summarize_latency(values) if values else None
    trend["p50_change_ms"] = (
        trend["last"]["p50_ms"] - trend["first"]["p50_ms"]
        if trend["first"] and trend["last"] else None
    )
    return trend


def load_timing(directory):
    sustained = directory / "sustained.json"
    if sustained.is_file():
        values = json.loads(sustained.read_text())
        windows = [(block["end"] - sum(block["end_to_end_ms"]) / 1000, block["end"])
                   for block in values["blocks"]]
        return values["end_to_end_ms"], windows, "sustained_estimated_from_case_output_mtime"
    samples, windows = [], []
    for path in sorted((directory / "cases").glob("**/latency.json")):
        values = json.loads(path.read_text())["end_to_end_ms"]
        end = path.stat().st_mtime
        windows.append((end - sum(values) / 1000, end))
        samples.extend(values)
    return samples, windows, "estimated_from_case_output_mtime"


def summarize_directory(directory, sensor_stream):
    samples = read_tegrastats(directory / "tegrastats-500ms.log")
    times, windows, method = load_timing(directory)
    sensors = observed_samples(
        sensor_stream, samples[0]["time"], samples[-1]["time"] + INTERVAL_SECONDS,
    ) if samples else []
    temp_samples = samples or sensors
    phases = directory / "phases.json"
    phase_data = json.loads(phases.read_text()) if phases.is_file() else {}
    cold = directory / "cold.json"
    sustained = directory / "sustained.json"
    trend = None
    if sustained.is_file():
        sustained_data = json.loads(sustained.read_text())
        start, end = sustained_data["started_at"], sustained_data["finished_at"]
        span = min(120, (end - start) / 2)
        trend = {
            "duration_seconds": sustained_data["duration_seconds"],
            "process_peak_rss_kib": sustained_data["process_peak_rss_kib"],
            "latency": latency_trend(sustained_data["blocks"], start, end, span),
        }
        for label, interval in (("first", (start, start + span)), ("last", (end - span, end))):
            trend[label] = {
                "temperature_c": summarize_thermals(temp_samples, [interval], sensors),
                "clock_and_fan": clock_and_fan(samples, sensors, [interval]),
            }
    build_paths = [directory / f"build-{edge}.txt" for edge in ("start", "end")]
    build = None
    if all(path.is_file() for path in build_paths):
        start, end = [datetime.fromisoformat(path.read_text().strip()).timestamp() for path in build_paths]
        interval = [(start, end)]
        build = {
            "duration_seconds": end - start,
            "power": summarize_power(samples, interval, 0),
            "system_memory_mib": system_memory(directory / "meminfo-500ms.log", interval),
            "temperature_c": summarize_thermals(temp_samples, interval, sensors),
        }
    return {
        "inference_window_method": method,
        "engine_build_window": build,
        "telemetry_samples": {"tegrastats": len(samples), "jtop": len(sensors)},
        "latency": summarize_latency(times) if times else None,
        "steady_trend": trend,
        "power_inference": summarize_power(samples, windows, len(times)),
        "power_idle": summarize_power(samples, [phase_data["idle"]], 0) if "idle" in phase_data else None,
        "temperature_c": summarize_thermals(temp_samples, windows, sensors),
        "clock_and_fan": clock_and_fan(samples, sensors, windows),
        "system_memory_mib": system_memory(directory / "meminfo-500ms.log", windows),
        "cold_start_and_rss": json.loads(cold.read_text()) if cold.is_file() and cold.stat().st_size else None,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--sensor-stream", type=Path)
    args = parser.parse_args()
    print(json.dumps(summarize_directory(args.directory, args.sensor_stream), indent=2))


if __name__ == "__main__":
    main()
