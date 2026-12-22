"""將桌機 GPU 原始量測整理成 Markdown 表格。"""
import argparse
from collections import Counter
import csv
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path
from statistics import median

from tools.attribution import desktop
from tools.attribution.sampling import latency


GPU_FIELDS = ("power.draw", "temperature.gpu", "clocks.current.sm", "clocks.current.memory")
MISSING = "—"


def table(headers, rows):
    def line(values):
        return "| " + " | ".join(map(str, values)) + " |"

    return "\n".join([line(headers), line(["---"] * len(headers)), *(line(row) for row in rows)])


def number(value):
    return f"{value:.3f}".rstrip("0").rstrip(".")


def read_result(directory):
    path = directory / "result.json"
    return json.loads(path.read_text()) if path.is_file() else None


def percentiles(samples):
    stats = latency(samples)
    return " / ".join(number(stats[f"p{p}_ms"]) for p in (50, 90, 99))


def latency_row(directory, result):
    if result is None:
        return ["缺結果" if directory.exists() else "未執行", MISSING, MISSING, MISSING]
    end_to_end = result["statistics"]["end_to_end_ms"]["samples_ms"]
    session = result["statistics"]["session_ms"]["samples_ms"]
    if len(end_to_end) != len(session):
        raise ValueError(f"{directory} 的端到端與 ORT session 樣本數不同")
    return [result["warmup"], len(end_to_end), percentiles(end_to_end), percentiles(session)]


def cold_row(results):
    if not results:
        return ["0/3", MISSING, MISSING, MISSING, MISSING, MISSING]
    first = [result["first_inference_seconds"] for result in results]
    return [
        f"{len(results)}/3", " / ".join(map(number, first)), number(median(first)),
        number(median(result["inference_seconds"] for result in results)),
        number(median(result["idle_rss_bytes"] for result in results) / 1024**2),
        number(median(result["inference_peak_rss_bytes"] for result in results) / 1024**2),
    ]


def numeric(value):
    try:
        measured = float((value or "").split()[0])
    except (IndexError, ValueError):
        return None
    return measured if math.isfinite(measured) else None


def gpu_timestamp(value, offset):
    try:
        parsed = datetime.fromisoformat(value.replace("/", "-"))
        if parsed.tzinfo is None:
            if offset is None:
                return None
            parsed = parsed.replace(tzinfo=timezone(timedelta(minutes=offset)))
        return parsed.timestamp()
    except (TypeError, ValueError):
        return None


def power_integral(samples, start, end, *, max_gap):
    covered_until = start
    joules = 0.0
    for (before, p0), (after, p1) in zip(samples, samples[1:]):
        begin, finish = max(before, start), min(after, end)
        if finish <= begin:
            continue
        # CSV 時間戳為毫秒精度，去除 epoch 浮點相減造成的次微秒誤差。
        gap = round(after - before, 6)
        if begin != covered_until or gap > max_gap or p0 is None or p1 is None:
            return None
        slope = (p1 - p0) / (after - before)
        a = p0 + slope * (begin - before)
        b = p0 + slope * (finish - before)
        joules += (a + b) / 2 * (finish - begin)
        covered_until = finish
        if covered_until == end:
            return joules
    return None


def infer_gpu(directory):
    result = read_result(directory)
    data = {"values": {field: [] for field in GPU_FIELDS}, "samples": 0,
            "joules": None, "inferences": 0, "status": "缺推論時間戳"}
    window = (result or {}).get("inference_window")
    if window is None:
        return data
    try:
        start, end = (float(window[key]) for key in ("start_unix_seconds", "end_unix_seconds"))
        period = float(window.get("gpu_sample_period_seconds", 0.5))
        count = window["inferences"]
        if not (math.isfinite(start) and math.isfinite(end) and start < end
                and math.isfinite(period) and period > 0
                and type(count) is int and count > 0):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        data["status"] = "推論時間窗無效"
        return data
    path = directory / "gpu-samples.csv"
    if not path.is_file():
        data["status"] = "缺 GPU 取樣"
        return data
    points = []
    indexes = set()
    with path.open(newline="") as source:
        rows = csv.DictReader(source, skipinitialspace=True)
        keys = {key.split()[0]: key for key in rows.fieldnames or () if key.strip()}
        for row in rows:
            timestamp = gpu_timestamp(row.get(keys.get("timestamp")) or "",
                                      window.get("gpu_timestamp_offset_minutes"))
            if timestamp is not None:
                indexes.add(row.get("index"))
                points.append((timestamp, {key: numeric(row.get(keys.get(key))) for key in GPU_FIELDS}))
    if not points or len(indexes) > 1:
        data["status"] = "GPU 時間或裝置不明"
        return data
    points.sort(key=lambda point: point[0])
    for timestamp, values in points:
        if start <= timestamp <= end:
            data["samples"] += 1
            for field, value in values.items():
                if value is not None:
                    data["values"][field].append(value)
    if not data["samples"]:
        data["status"] = "區間無 GPU 取樣"
        return data
    power = [(timestamp, values["power.draw"]) for timestamp, values in points]
    if data["values"]["power.draw"] and len({time for time, _ in power}) == len(power):
        data["joules"] = power_integral(power, start, end, max_gap=2 * period)
    if data["joules"] is None:
        data["status"] = "功耗覆蓋不足"
    else:
        data["status"] = None
        data["inferences"] = count
    return data


def gpu_row(directories):
    readings = [infer_gpu(directory) for directory in directories
                if (directory / "result.json").is_file() or (directory / "gpu-samples.csv").is_file()]
    values = {field: [sample for reading in readings for sample in reading["values"][field]]
              for field in GPU_FIELDS}
    count = sum(reading["samples"] for reading in readings)
    energy = sum(reading["joules"] or 0 for reading in readings)
    inferences = sum(reading["inferences"] for reading in readings)
    statuses = Counter(reading["status"] for reading in readings if reading["status"])
    return [count, *(
        f"{number(median(samples))} / {number(max(samples))} ({len(samples)})"
        if samples else MISSING for samples in values.values()
    ), f"{number(energy / inferences)} ({inferences})" if inferences else MISSING,
        "；".join(f"{status} {times}" for status, times in statuses.items()) or MISSING]


def render_groups(title, common, groups):
    warm_rows, cold_rows, gpu_rows = [], [], []
    for key, warm, cold in groups:
        cold_results = [result for directory in cold if (result := read_result(directory)) is not None]
        warm_rows.append(key + latency_row(warm, read_result(warm)))
        cold_rows.append(key + cold_row(cold_results))
        gpu_rows.append(key + ["延遲"] + gpu_row([warm]))
        gpu_rows.append(key + ["冷啟動"] + gpu_row(cold))
    return "\n\n".join([
        title,
        "## 暖機後延遲",
        "百分位數由原始樣本線性插值，依 p50／p90／p99 排列。缺結果表示已建立跑次目錄，但未寫出結果檔。",
        table(common + ["暖機", "筆數", "端到端（ms）", "ORT session（ms）"], warm_rows),
        "## 冷啟動與 RSS",
        "原始冷啟動值按輪序列出。首筆推論與 RSS 欄為已完成輪次的中位數。",
        table(common + ["完成", "冷啟動原始值（s）", "冷啟動中位數（s）", "首筆推論（s）",
                        "閒置 RSS（MiB）", "峰值 RSS（MiB）"], cold_rows),
        "## 推論區間 GPU 遙測",
        "各欄為區間內原始樣本的中位數／觀測最大值（有效筆數）。能耗使用區間邊界的線性插值與梯形積分，"
        "按有完整功耗覆蓋的推論次數加權。大於兩個取樣週期的缺口使能耗缺測。缺推論時間戳的跑次保留缺測標記。",
        table(common + ["階段", "區間取樣數", "功耗（W）", "溫度（°C）",
                        "SM 時脈（MHz）", "記憶體時脈（MHz）", "J／推論（有效次數）",
                        "缺測跑次"], gpu_rows),
    ]) + "\n"


def groups_from_plan(root, steps, labels):
    for step in steps:
        if not step.round:
            yield labels(step), root / step.name, [
                root / replace(step, round=repeat).name for repeat in (1, 2, 3)
            ]


def render(root):
    groups = groups_from_plan(root, desktop.plan(), lambda step: [step.language, step.ep, step.n])
    return render_groups("# 階段二桌機 GPU 量測", ["實作", "EP", "N"], groups)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("results", type=Path, help="desktop.py 的 --output 目錄")
    parser.add_argument("--supplement", action="store_true", help="讀取 Python 引擎補測矩陣")
    args = parser.parse_args()
    if not args.results.is_dir():
        parser.error(f"找不到結果目錄 {args.results}")
    if args.supplement:
        from tools.attribution import supplement_driver
        groups = groups_from_plan(args.results, supplement_driver.plan(), lambda step: [
            step.comparison, step.configuration, step.allocator, step.n,
        ])
        report = render_groups("# Python 引擎補測", ["對照", "引擎", "allocator", "N"], groups)
    else:
        report = render(args.results)
    print(report, end="")


if __name__ == "__main__":
    main()
