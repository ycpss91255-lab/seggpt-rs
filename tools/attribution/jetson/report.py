"""依同組程序對號彙整重跑、延遲、能耗及 RSS。"""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import re

from tools.attribution.jetson.protocol import PHASES
from tools.attribution.jetson.summary import interval


CELL = r"(?:cuda|tensorrt)-n[1248]-(?:warm|cold)"
ATTEMPT = re.compile(rf"({CELL})-\d+-(python|rust)-flagged-\d+")
LANGUAGES = ("python", "rust")


def differences(pairs, getter):
    values = []
    for pair in pairs:
        if all(pair.get(lang, {}).get("status") == "complete" for lang in LANGUAGES):
            python, rust = (getter(pair[lang]) for lang in LANGUAGES)
            if python is not None and rust is not None:
                values.append((python, rust))
    result = interval([rust - python for python, rust in values])
    for i, lang in enumerate(LANGUAGES):
        result[lang] = interval([v[i] for v in values])
    base = result["python"]["mean"]
    result["percent_python"] = 100 * result["mean"] / base if base else None
    return result


def metrics(pairs, warm):
    def rss(row, stage):
        value = row.get(f"{stage}_rss_kib")
        return None if value is None else value / 1024

    latency = {}
    for phase in (*PHASES, "end_to_end_ms"):
        for percentile in ("p50", "p90", "p99") if warm else ("p50",):
            latency[f"{phase}.{percentile}"] = differences(
                pairs, lambda row: row["latency_ms"].get(phase, {}).get(percentile))
    if not warm:
        for key in ("ready_ms", "first_ms", "startup_to_first_ms"):
            latency[key] = differences(pairs, lambda row: row.get(key))
    data = {"latency_ms": latency,
            "rss_mib": {stage: differences(pairs, lambda row: rss(row, stage)) for stage in ("idle", "peak")}}
    if warm:
        data["energy_j"] = {
            key: differences(pairs, lambda row: row.get("power", {}).get(key, {}).get("joules_per_inference"))
            for key in ("module_three_rail", "VDD_CPU_CV")}
    return data


def report(group, exclude):
    raw = group / "raw"
    if not raw.is_dir():
        raise ValueError("缺少 raw，無法統計重跑")
    summary = group / "summary.json"
    if not summary.is_file():
        summary = raw / "summary.json"
    groups = defaultdict(lambda: defaultdict(dict))
    flagged, excluded = [], set()
    retries = Counter()
    for path in (raw / "attempts").glob("*"):
        match = ATTEMPT.fullmatch(path.name)
        if match and path.is_dir():
            retries[match.groups()] += 1
    for row in json.loads(summary.read_text())["runs"]:
        ep, n, mode, number, lang = row["step"]
        if mode not in ("warm", "cold"):
            continue
        cell = f"{ep}-n{n}-{mode}"
        if not re.fullmatch(CELL, cell) or lang not in LANGUAGES or not isinstance(number, int):
            raise ValueError("無效的程序識別")
        pair = groups[cell][number]
        if lang in pair:
            raise ValueError("重複的程序識別")
        pair[lang] = row
        name = f"{cell}-{number}-{lang}"
        check = row.get("host_check")
        final = raw / name / "result.json"
        if check is None and final.is_file():
            check = json.loads(final.read_text()).get("host_check")
        if (check or {}).get("flagged"):
            flagged.append(name)
            if exclude:
                excluded.add(f"{cell}-{number}")
    cells = {}
    for cell, runs in sorted(groups.items()):
        pairs = [pair for number, pair in runs.items() if f"{cell}-{number}" not in excluded]
        cells[cell] = dict(retries={lang: retries[cell, lang] for lang in LANGUAGES},
                           **metrics(pairs, cell.endswith("-warm")))
    return dict(exclude_flagged=exclude, excluded_pairs=sorted(excluded), flagged=sorted(flagged),
                retries_total=sum(retries.values()), cells=cells)


def markdown(data):
    def estimate(info):
        bounds = info["ci95"]
        if info["mean"] is None:
            return "—"
        ci = f"[{bounds[0]:.4f}, {bounds[1]:.4f}]" if bounds else "—"
        return f'{info["mean"]:.4f} {ci}'

    lines = ["# 主矩陣配對結果", "", f'重跑共 {data["retries_total"]} 次，含排除前的全部嘗試。',
             "", "最後仍被標記的程序：" + ("、".join(data["flagged"]) or "無"),
             "", "整對排除：" + ("、".join(data["excluded_pairs"]) or "無"), "",
             "| 格 | Python 重跑 | Rust 重跑 |", "|---|---:|---:|"]
    for cell, row in data["cells"].items():
        lines.append(f'| {cell} | {row["retries"]["python"]} | {row["retries"]["rust"]} |')
    lines += ["", "各欄列均值與 95% t 區間（自由度為有效對數減一）。百分比為配對差均值除以同批 Python 均值。"
              "缺值逐指標排除整對，— 表示資料不足。"]
    for section, title in (("energy_j", "暖機每次推論能耗（J）"), ("rss_mib", "RSS（MiB）"),
                           ("latency_ms", "延遲（ms）")):
        lines += ["", "## " + title, "", "| 格 | 指標 | 對數 | Python | Rust | Rust − Python | 相對 Python |",
                  "|---|---|---:|---|---|---|---:|"]
        for cell, row in data["cells"].items():
            for key, item in row.get(section, {}).items():
                pct = item["percent_python"]
                relative = "—" if pct is None else f"{pct:.2f}%"
                lines.append(f'| {cell} | {key} | {item["count"]} | {estimate(item["python"])} | '
                             f'{estimate(item["rust"])} | {estimate(item)} | {relative} |')
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("group", type=Path)
    parser.add_argument("--exclude-flagged", action="store_true")
    args = parser.parse_args(argv)
    data = report(args.group, args.exclude_flagged)
    dest = args.group / ("report-excluded" if args.exclude_flagged else "report")
    dest.with_suffix(".json").write_text(json.dumps(data, indent=2, allow_nan=False) + "\n")
    dest.with_suffix(".md").write_text(markdown(data))


if __name__ == "__main__":
    main()
