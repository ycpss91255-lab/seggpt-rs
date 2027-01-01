"""比較 JP7 各組的程序 p50 與逐筆 CPU 頻率分布。

各組先以 summary 模組彙整 raw，將輸出存為組目錄中的 summary.json。
執行 python3 -m tools.attribution.jetson.compare [根目錄]，預設讀取
output/i46-v2，在根目錄產生 compare.json 與 compare.md。
"""

import argparse
from collections import Counter, defaultdict
from functools import lru_cache
import json
from math import exp, lgamma, log1p, sqrt
from pathlib import Path
from statistics import mean, median, variance

from tools.attribution.jetson.protocol import PHASES
from tools.attribution.jetson.summary import critical_value, interval


CONTROLS = ("a2-preallocated", "a2-postprocess-cached", "cv2-one-thread",
            "pinned-cpu4-7", "iobinding")
BASELINES = {**dict.fromkeys(CONTROLS, "main"), "prewarm": "main-ref"}
LANGUAGES = ("python", "rust")
METRICS = PHASES + ("end_to_end_ms",)


@lru_cache(maxsize=1024)
def t95(df):
    """Welch 自由度可為小數，以二分法求雙尾 95% 臨界值。"""
    if df >= 31 or float(df).is_integer():
        return critical_value(int(df) if df < 31 else df)
    # P(|T| ≤ t) = I_x(1/2, df/2)，以不完全 Beta 的正項級數計算。
    b = df / 2
    scale = 2 * exp(lgamma(b + 0.5) - lgamma(0.5) - lgamma(b))
    lo, hi = 0.0, 13.0
    for _ in range(40):
        t = (lo + hi) / 2
        x = t*t / (df + t*t)
        total = term = 1.0
        k = 0
        while term > total * 1e-15:
            term *= x * (b + 0.5 + k) / (1.5 + k)
            total += term
            k += 1
        if scale * sqrt(x) * exp(b * log1p(-x)) * total < 0.95:
            lo = t
        else:
            hi = t
    return (lo + hi) / 2


def welch(control, baseline):
    n, m = len(control), len(baseline)
    delta = mean(control) - mean(baseline) if n and m else None
    result = dict(control_count=n, main_count=m, mean=delta, ci95=None, df=None)
    if min(n, m) >= 2:
        a, b = variance(control) / n, variance(baseline) / m
        margin = 0
        if a + b:
            df = (a + b)**2 / (a*a / (n - 1) + b*b / (m - 1))
            result["df"] = df
            margin = t95(df) * sqrt(a + b)
        result["ci95"] = [delta - margin, delta + margin]
    return result


def frequency(directory, cell, language, runs):
    bins = defaultdict(list)
    post = Counter()
    missing_khz = missing_samples = 0
    for pair, run in runs.items():
        path = directory / "raw" / f"{cell}-{pair}-{language}" / "result.json"
        if not path.is_file():
            missing_samples += run["inferences"]
            continue
        raw = json.loads(path.read_text())
        samples = [event for event in raw["events"] if event["event"] == "sample"]
        if (raw.get("step", run["step"]) != run["step"] or raw.get("status", "complete") != "complete"
                or len(samples) != run["inferences"]):
            raise ValueError(f"{cell}-{pair}-{language} 原始紀錄與摘要不符")
        for sample in samples:
            post[sample.get("post_cpu_khz")] += 1
            khz = sample.get("pre_cpu_khz")
            if khz is None:
                missing_khz += 1
            else:
                bins[int(khz)].append(sample["preprocess_ms"])
    missing_post = post.pop(None, 0)
    return dict(post_bins=[dict(khz=int(k), count=v) for k, v in sorted(post.items())],
                missing_post_khz=missing_post, missing_samples=missing_samples, missing_khz=missing_khz,
                bins=[dict(khz=k, count=len(v), p50_ms=median(v)) for k, v in sorted(bins.items())])


def read_group(directory):
    path = directory / "summary.json"
    if not path.exists():
        path = directory / "raw" / "summary.json"
    cells = {}
    for run in json.loads(path.read_text())["runs"]:
        ep, n, mode, pair, language = run["step"]
        if mode not in ("warm", "cold"):
            continue
        if ep not in ("cuda", "tensorrt") or n not in (1, 2, 4, 8) or not isinstance(pair, int):
            raise ValueError("未知的實驗格")
        cell = f"{ep}-n{n}-{mode}"
        sides = cells.setdefault(cell, {lang: {} for lang in LANGUAGES})
        if run["status"] == "complete":
            sides[language][pair] = run
    return cells


def compare_cell(control, baseline, reference="main"):
    metrics = {}
    for key in METRICS:
        def values(side):
            return {pair: run["latency_ms"][key]["p50"] for pair, run in side.items()}

        current = {lang: values(control[lang]) for lang in LANGUAGES}
        python, rust = current["python"], current["rust"]
        changes = {}
        for lang in LANGUAGES:
            change = welch(list(current[lang].values()), list(values(baseline.get(lang, {})).values()))
            if reference != "main":
                change["reference_count"] = change.pop("main_count")
            changes[lang] = change
        metrics[key] = {
            "paired_rust_minus_python": interval([rust[p] - python[p] for p in rust.keys() & python.keys()]),
            ("welch_control_minus_main" if reference == "main" else "welch_control_minus_reference"): changes,
        }
    return metrics


def estimate(item):
    if item["mean"] is None:
        return "—"
    bounds = item["ci95"]
    ci = f"[{bounds[0]:.4f}, {bounds[1]:.4f}]" if bounds else "—"
    return f'{item["mean"]:.4f} {ci}'


def markdown(report):
    lines = [
        "# 程序 p50 差異（ms）", "",
        "列出均值差與 95% CI。組內依對號配對。跨組為不同程序，使用非配對 Welch 區間，"
        "各端使用全部完成程序。正值表示較慢，— 表示資料不足。", "",
        "| 對照組 | 基準組 | 格 | 指標 | 對數 | Rust − Python | Python 程序數（對照／基準） | Python 對照 − 基準 "
        "| Rust 程序數（對照／基準） | Rust 對照 − 基準 |",
        "|---|---|---|---|---:|---|---:|---|---:|---|",
    ]
    for group, cells in report["controls"].items():
        for cell, metrics in cells.items():
            for metric, item in metrics.items():
                paired = item["paired_rust_minus_python"]
                row = [group, report["baselines"][group], cell, metric, str(paired["count"]), estimate(paired)]
                for lang in LANGUAGES:
                    change = item.get("welch_control_minus_main", item.get("welch_control_minus_reference"))[lang]
                    count = change.get("main_count", change.get("reference_count"))
                    row.extend([f'{change["control_count"]}／{count}', estimate(change)])
                lines.append("| " + " | ".join(row) + " |")
    lines.extend(["", "## 逐筆前處理與前處理前後 CPU 頻率", "",
                  "缺頻率與缺原始樣本分列筆數，不納入 p50。", "",
                  "| 組 | 格 | 語言 | 取樣點 | kHz | 筆數 | 前處理 p50（ms） |", "|---|---|---|---|---:|---:|---:|"])
    for group, cells in report["frequency"].items():
        for cell, sides in cells.items():
            for lang, data in sides.items():
                start = f"| {group} | {cell} | {lang} |"
                for entry in data["bins"]:
                    lines.append(f'{start} pre_cpu_khz | {entry["khz"]} | {entry["count"]} | {entry["p50_ms"]:.4f} |')
                for entry in data["post_bins"]:
                    lines.append(f'{start} post_cpu_khz | {entry["khz"]} | {entry["count"]} | — |')
                for key, label in (("missing_samples", "缺原始樣本"), ("missing_khz", "pre_cpu_khz"),
                                   ("missing_post_khz", "post_cpu_khz")):
                    if data[key]:
                        lines.append(f"{start} {label} | — | {data[key]} | — |")
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, nargs="?", default=Path("output/i46-v2"))
    parser.add_argument("--control", choices=BASELINES, action="append")
    args = parser.parse_args(argv)
    root = args.root
    selected = args.control or [*CONTROLS, *(["prewarm"] if (root / "prewarm").exists() else [])]
    baselines = {group: BASELINES[group] for group in selected}
    report = {"controls": {}, "frequency": {}, "baselines": baselines, "welch_design": "independent_unpaired"}
    groups = {name: read_group(root / name) for name in dict.fromkeys([*baselines.values(), *selected])}
    for group, cells in groups.items():
        report["frequency"][group] = {
            cell: {lang: frequency(root / group, cell, lang, sides[lang]) for lang in LANGUAGES}
            for cell, sides in cells.items()
        }
        if group in baselines:
            reference = baselines[group]
            report["controls"][group] = {
                cell: compare_cell(sides, groups[reference].get(cell, {}), reference) for cell, sides in cells.items()
            }
    (root / "compare.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
    (root / "compare.md").write_text(markdown(report))


if __name__ == "__main__":
    main()
