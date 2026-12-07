"""將桌機 GPU 原始量測整理成 Markdown 表格。"""
import argparse
import csv
from dataclasses import replace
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


def gpu_row(directories):
    values = {field: [] for field in GPU_FIELDS}
    count = 0
    for directory in directories:
        path = directory / "gpu-samples.csv"
        if not path.is_file():
            continue
        with path.open(newline="") as source:
            rows = csv.DictReader(source, skipinitialspace=True)
            keys = {key.split()[0]: key for key in rows.fieldnames or () if key.strip()}
            for row in rows:
                if not (row.get(keys.get("timestamp")) or "").strip():
                    continue
                count += 1
                for field, samples in values.items():
                    tokens = (row.get(keys.get(field)) or "").split()
                    try:
                        value = float(tokens[0]) if tokens else math.nan
                    except ValueError:
                        continue
                    if math.isfinite(value):
                        samples.append(value)
    return [count, *(
        f"{number(median(samples))} / {number(max(samples))} ({len(samples)})"
        if samples else MISSING for samples in values.values()
    )]


def render(root):
    warm_rows, cold_rows, gpu_rows = [], [], []
    for step in desktop.plan():
        if step.round:
            continue
        key = [step.language, step.ep, step.n]
        warm = root / step.name
        cold = [root / replace(step, round=repeat).name for repeat in (1, 2, 3)]
        cold_results = [result for directory in cold if (result := read_result(directory)) is not None]
        warm_rows.append(key + latency_row(warm, read_result(warm)))
        cold_rows.append(key + cold_row(cold_results))
        gpu_rows.append(key + ["延遲"] + gpu_row([warm]))
        gpu_rows.append(key + ["冷啟動"] + gpu_row(cold))
    common = ["實作", "EP", "N"]
    return "\n\n".join([
        "# 階段二桌機 GPU 量測",
        "## 暖機後延遲",
        "百分位數由原始樣本線性插值，依 p50／p90／p99 排列。缺結果表示已建立跑次目錄，但未寫出結果檔。",
        table(common + ["暖機", "筆數", "端到端（ms）", "ORT session（ms）"], warm_rows),
        "## 冷啟動與 RSS",
        "原始冷啟動值按輪序列出。首筆推論與 RSS 欄為已完成輪次的中位數。",
        table(common + ["完成", "冷啟動原始值（s）", "冷啟動中位數（s）", "首筆推論（s）",
                        "閒置 RSS（MiB）", "峰值 RSS（MiB）"], cold_rows),
        "## GPU 遙測",
        "各欄為中位數／觀測最大值（有效樣本數）。冷啟動合併各輪的取樣，包含未完成跑次已產出的遙測。",
        table(common + ["階段", "CSV 筆數", "功耗（W）", "溫度（°C）",
                        "SM 時脈（MHz）", "記憶體時脈（MHz）"], gpu_rows),
    ]) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("results", type=Path, help="desktop.py 的 --output 目錄")
    args = parser.parse_args()
    if not args.results.is_dir():
        parser.error(f"找不到結果目錄 {args.results}")
    print(render(args.results), end="")


if __name__ == "__main__":
    main()
