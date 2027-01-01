"""彙整 DGX 原始事件，輸出程序配對差、消融拆解、漂移與 HTTP 結果。"""

import argparse
from collections import defaultdict
import json
from math import ceil, sqrt
from pathlib import Path
from statistics import mean, median, stdev

from rust.jetson.deployment_summary import percentile
from tools.attribution.dgx import telemetry
from tools.attribution.jetson.protocol import PHASES, latencies


# 雙尾 95% 的 Student t 臨界值，依自由度排列。
T95 = (12.706205, 4.302653, 3.182446, 2.776445, 2.570582, 2.446912, 2.364624, 2.306004, 2.262157)


VERSIONS = (("rust", "baseline"), ("rust", "optimized"), ("optimized", "baseline"))
OPTIMIZED = (("rust-optimized", "optimized"), ("rust-optimized", "rust"))
COMPARISONS = {
    "matrix": (*VERSIONS, ("pre", "baseline"), ("post", "baseline"), *OPTIMIZED,
               ("rust-pre", "rust"), ("rust-post", "rust"),
               ("optimized-cv1", "optimized"), ("rust-optimized", "optimized-cv1")),
    "tail": (*VERSIONS, *OPTIMIZED),
    "http-workers": VERSIONS,
    "memory": VERSIONS,
    "http-parser": (("split", "optimized"), ("rust", "split"), ("rust", "optimized")),
    "http-cores": (("split-big", "split-mixed"), ("rust-big", "rust-mixed"),
                   ("rust-big", "split-big"), ("rust-mixed", "split-mixed")),
    "core": (("shared", "optimized"), ("rust-optimized", "shared"), ("rust-optimized", "optimized"),
             ("rust", "shared"), ("rust", "optimized")),
    "startup": (("rust", "baseline"), ("pyc", "baseline"), ("tensors-nocv2", "tensors"),
                ("openblas1", "baseline"), ("isolated", "baseline"), ("lazy", "baseline"),
                ("lean", "baseline"), ("tensors-lean", "tensors-nocv2"), ("rust", "lean"),
                ("rust", "tensors-lean")),
    "cores": (("python-t10-big", "python-t10-any"), ("rust-t10-big", "rust-t10-any"),
              ("rust-t10-big", "python-t10-big")),
}


def interval(values):
    if not values:
        return {"count": 0, "mean": None, "ci95": None}
    center = mean(values)
    bounds = None
    if len(values) > 1:
        margin = T95[len(values) - 2] * stdev(values) / sqrt(len(values))
        bounds = [center - margin, center + margin]
    return {"count": len(values), "mean": center, "ci95": bounds}


def latency(samples):
    row = {f"{phase}.{name}": value for phase, values in latencies(samples).items()
           for name, value in values.items()}
    outside = sorted(sample["preprocess_ms"] + sample["postprocess_ms"] for sample in samples)
    row.update({f"outside_session_ms.p{p}": percentile(outside, p / 100) for p in (50, 90, 99)})
    return row


def conditions(gpu, system, start, end, big_cores):
    row = {}
    for key, value in telemetry.window(gpu, system, start, end, big_cores).items():
        if isinstance(value, dict) and "median" in value:
            row.update({f"{key}.{name}": number for name, number in value.items()})
        elif value is not None:
            row[key] = value
    return row


def split(result):
    samples = [event for event in result["events"] if event["event"] == "sample"]
    return samples, {event["event"]: event for event in result["events"] if event["event"] != "sample"}


def metrics(result, gpu, system, big_cores):
    samples, markers = split(result)
    start, end = markers["begin"]["time"], markers["done"]["time"]
    row = {**latency(samples), **conditions(gpu, system, start, end, big_cores), "inferences": len(samples),
           "ready_ms": 1000 * (markers["ready"]["time"] - result["started"]),
           "idle_rss_kib": markers["ready"]["VmRSS"], "peak_rss_kib": markers["done"]["VmHWM"]}
    if "cv_threads" in markers["ready"]:
        row["cv_threads"] = markers["ready"]["cv_threads"]
    previous = result["started"]
    for event in result["events"]:
        if event["event"] == "stage":
            name = event["name"]
            if name in ("interpreter", "process"):
                name = "runtime"
            if name == "session":
                row["load_ms"] = 1000 * (previous - result["started"])
                row["trim_ms"] = 1000 * (markers["ready"]["time"] - event["time"])
            row.update({f"stage_ms.{name}": 1000 * (event["time"] - previous), f"rss_kib.{name}": event["VmRSS"],
                        f"anon_kib.{name}": event["RssAnon"]})
            previous = event["time"]
    if result["cell"]["mode"] == "long":
        totals = [sum(sample[phase] for phase in PHASES) for sample in samples]
        order = sorted(range(len(samples)), key=totals.__getitem__)
        row["end_to_end_ms.p99.9"] = percentile([totals[i] for i in order], 0.999)
        row["end_to_end_ms.max"] = totals[order[-1]]
        if "gc" in samples[0]:
            durations = [ms for sample in samples for _, ms in sample["gc"]]
            slowest = order[-ceil(len(samples) / 100):]
            row["gc.samples"] = sum(bool(sample["gc"]) for sample in samples)
            row["gc.ms_total"] = sum(durations)
            row["gc.ms_max"] = max(durations, default=0)
            row["gc.slowest_1pct"] = mean(bool(samples[i]["gc"]) for i in slowest)
    if "convert_ms" in samples[0]:
        row["convert_ms.p50"] = median(sample["convert_ms"] for sample in samples)
    if result["cell"]["mode"] == "cold":
        row["first_ms"] = sum(samples[0][phase] for phase in PHASES)
        row["startup_to_first_ms"] = 1000 * (samples[0]["time"] - result["started"])
    elif power := telemetry.energy(gpu, start, end, len(samples)):
        row.update({key: power[key] for key in ("joules_per_inference", "average_w", "coverage_fraction")})
    if "minor_faults" in samples[0]:
        for index, phase in enumerate(PHASES):
            row[f"minor_faults.{phase.removesuffix('_ms')}"] = median(
                sample["minor_faults"][index] for sample in samples)
    return row


def key(cell):
    parts = (cell["suite"], cell["ep"], f"n{cell['n']}", cell.get("mode") or cell.get("load"), cell.get("variant"))
    return "/".join(filter(None, parts))


def paired(runs):
    groups = defaultdict(lambda: defaultdict(dict))
    for cell, row in runs:
        groups[key(cell)][cell["pair"]][cell["language"]] = row
    report = {}
    for name, rounds in groups.items():
        complete = [rounds[pair] for pair in sorted(rounds) if len(rounds[pair]) == 2]
        if not complete:
            continue
        report[name] = {}
        for metric in complete[0]["python"]:
            values = [[sides[language].get(metric) for sides in complete] for language in ("python", "rust")]
            if not all(isinstance(value, (int, float)) for side in values for value in side):
                continue
            python, rust = values
            report[name][metric] = {
                "python": python, "rust": rust,
                "python_median": median(python), "rust_median": median(rust),
                "difference": interval([b - a for a, b in zip(python, rust)]),
                "percent": interval([100 * (b - a) / a for a, b in zip(python, rust)]) if all(python) else None,
            }
    return report


def compare(runs):
    """同一輪內兩個變體相減。核心配置對照另以語言區分。"""
    groups = defaultdict(lambda: defaultdict(dict))
    for cell, row in runs:
        role = cell.get("variant")
        if cell["suite"] == "cores":
            role = f"{cell['language']}-{role}"
        name = "/".join(filter(None, (cell["suite"], cell["ep"], f"n{cell['n']}", cell.get("load"))))
        groups[name, cell["suite"]][cell["pair"]][role] = row
    report = defaultdict(dict)
    for (name, suite), rounds in groups.items():
        for candidate, reference in COMPARISONS.get(suite, ()):
            complete = [row for _, row in sorted(rounds.items()) if {candidate, reference} <= row.keys()]
            for metric in complete[0][reference] if complete else ():
                before, after = ([row[role].get(metric) for row in complete] for role in (reference, candidate))
                if not all(isinstance(value, (int, float)) for value in before + after):
                    continue
                report[name].setdefault(f"{candidate}-{reference}", {})[metric] = {
                    "reference": before, "candidate": after,
                    "reference_median": median(before), "candidate_median": median(after),
                    "difference": interval([b - a for a, b in zip(before, after)]),
                    "percent": interval([100 * (b - a) / a for a, b in zip(before, after)]) if all(before) else None}
    return dict(report)


def decompose(values, rewrite):
    """依序套用固定 allocator 門檻與改寫，另列預設 allocator 下只改寫的結果。"""
    combined = values[f"allocator-{rewrite}"]
    return {"allocator_ms": values["baseline"] - values["allocator"],
            "implementation_ms": values["allocator"] - combined,
            "remaining_ms": combined - values["rust"],
            "total_ms": values["baseline"] - values["rust"],
            "default_rewrite_ms": values["baseline"] - values[rewrite],
            "default_remaining_ms": values[rewrite] - values["rust"]}


def ablation(runs):
    groups = defaultdict(lambda: defaultdict(dict))
    for cell, row in runs:
        if cell["suite"] == "ablation":
            groups[cell["n"]][cell["pair"]][cell["variant"]] = row["preprocess_ms.p50"]
    report = {}
    for n, rounds in groups.items():
        rounds = [row for row in rounds.values() if len(row) == 7]
        report[f"n{n}"] = {
            "p50_ms": {variant: [row[variant] for row in rounds] for variant in (rounds[0] if rounds else ())},
            "parts": {rewrite: {part: interval([decompose(row, rewrite)[part] for row in rounds])
                                for part in ("allocator_ms", "implementation_ms", "remaining_ms", "total_ms",
                                             "default_rewrite_ms", "default_remaining_ms")}
                      for rewrite in ("preallocated", "blob")},
        }
    return report


def drift(result, gpu, seconds=120):
    samples, markers = split(result)
    start, end = markers["begin"]["time"], markers["done"]["time"]
    return {label: {**latency([sample for sample in samples if low <= sample["time"] <= high]),
                    **conditions(gpu, [], low, high, set())}
            for label, low, high in (("first", start, start + seconds), ("last", end - seconds, end))}


def http(result, gpu, system):
    start = result["started_unix"]
    end = start + result["duration_seconds"]
    stats = result["minutes"][0]
    completed = round(stats["completed_per_second"] * result["duration_seconds"])
    power = telemetry.energy(gpu, start, end, completed) if completed else None
    rss = [point["worker_rss_kib"] for point in system if "worker_rss_kib" in point]
    return {"completed_per_second": stats["completed_per_second"], "offered": stats["offered"],
            "errors": stats["errors"], **{name: stats[f"{name}_ms"] for name in ("p50", "p90", "p99")},
            "attempts_mean": mean(row.get("attempts", 1) for row in result["samples"]),
            "rss_peak_kib": max(rss), **({"joules_per_inference": power["joules_per_inference"]} if power else {})}


def read_lines(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def diagnostics(raw):
    report = {}
    if (path := raw / "startup.json").is_file():
        commands = json.loads(path.read_text())["commands"]
        report["startup_ms"] = {name: {**interval(times), "median": median(times)}
                                for name, times in commands.items()}
    if (path := raw / "png.json").is_file():
        runs = []
        for item in json.loads(path.read_text()):
            times = item["decode_ms"]
            cell = {"suite": "png", "ep": "cpu", "n": 1, "pair": item["pair"], "language": item["language"]}
            runs.append((cell, {"first_ms": times[0], "repeat_ms": median(times[1:])}))
        report["png"] = paired(runs).get("png/cpu/n1", {})
    if (path := raw / "memory.json").is_file():
        runs = []
        for item in json.loads(path.read_text()):
            cell = {"suite": "memory", "ep": item["ep"], "n": item["n"], "load": f"w{item['count']}",
                    "variant": item["variant"], "pair": item["pair"]}
            runs.append((cell, item["total"]))
        report["memory"] = compare(runs)
    for path in sorted(raw.glob("imports-*/importtime.log")):
        modules = {}
        for line in path.read_text().splitlines():
            parts = line.removeprefix("import time:").split("|", 2)
            if len(parts) == 3 and all(number.strip().isdigit() for number in parts[:2]):
                modules[parts[2].strip()] = {"self": int(parts[0]), "cumulative": int(parts[1])}
        report.setdefault("importtime_us", {})[path.parent.name.removeprefix("imports-")] = modules
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("raw", type=Path)
    args = parser.parse_args()
    paths = sorted(args.raw.glob("*/result.json"))
    big_cores = set(json.loads((args.raw / "machine.json").read_text())["big_cores"]) if paths else set()
    runs, sustained, failed = [], {}, []
    for path in paths:
        result = json.loads(path.read_text())
        if result["status"] != "complete":
            failed.append(path.parent.name)
            continue
        cell = result["cell"]
        gpu, system = (read_lines(path.with_name(f"{name}.jsonl")) for name in ("gpu", "system"))
        runs.append((cell, http(result, gpu, system) if cell["suite"].startswith("http")
                     else metrics(result, gpu, system, big_cores)))
        if cell["suite"] == "sustain":
            sustained[f"{cell['ep']}/{cell['language']}"] = drift(result, gpu)
    print(json.dumps({"processes": [{"cell": cell, **row} for cell, row in runs], "failed": failed,
                      "paired_rust_minus_python": paired(runs), "comparisons": compare(runs), "ablation": ablation(runs),
                      "sustained_drift": sustained, **diagnostics(args.raw)}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
