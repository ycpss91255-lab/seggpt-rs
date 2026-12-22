"""稽核桌機負載，產生可續跑的低負載配對重測清單。"""
import argparse
from dataclasses import asdict
from hashlib import file_digest
import json
import math
from pathlib import Path
from statistics import median
from time import sleep

from tools.attribution import desktop
from tools.attribution.cpu_usage import external_intervals


def summarize_external(samples, threshold):
    intervals = external_intervals(samples)
    wall = samples[-1]["seconds"] - samples[0]["seconds"]
    coverage = sum(dt for dt, _ in intervals)
    mean = sum(dt * cores for dt, cores in intervals) / coverage if coverage else None
    if mean is None:
        status = "unverified"
    elif threshold is None:
        status = "observed"
    else:
        status = "high" if mean > threshold else "within_threshold"
    return {"status": status, "coverage_seconds": coverage, "wall_seconds": wall,
            "mean_cores": mean, "max_cores": max((cores for _, cores in intervals), default=None),
            "threshold_cores": threshold}


def audit(source, threshold=None, *, steps=None):
    loads, selected = [], {}
    for step in desktop.plan() if steps is None else steps:
        result = json.loads((source / step.name / "result.json").read_text())
        samples = [sample["loadavg_1m"] for sample in result["host_samples"]]
        if not samples or any(not math.isfinite(value) or value < 0 for value in samples):
            raise ValueError(f"{step.name} 缺少有效的主機負載樣本")
        maximum = max(samples)
        external = summarize_external(result["host_samples"], threshold)
        stats = result.get("statistics", {}).get("end_to_end_ms", {})
        tail = bool(not step.round and stats and stats["p99_ms"] >= 2 * stats["p50_ms"])
        loads.append({**asdict(step), "median": median(samples), "maximum": maximum,
                      "samples": len(samples), "external": external, "tail": tail})
        key = (step.ep, step.n, bool(step.round))
        if external["status"] == "high":
            selected[key] = "external_cpu"
        elif external["status"] == "unverified":
            selected.setdefault(key, "unverified")

    runs = []
    for cold in (False, True):
        pairs = sorted((ep, n) for ep, n, phase in selected if phase == cold)
        for index, (ep, n) in enumerate(pairs):
            for repeat in ((1, 2, 3) if cold else (0,)):
                # 首組先跑原順序的另一端，接續跨組及輪次交換。
                order = ("python", "rust") if (index + repeat) % 2 else ("rust", "python")
                for language in order:
                    step = desktop.Run(language, ep, n, repeat)
                    runs.append({**asdict(step), "reason": selected[ep, n, cold]})
    return {"external_cores_threshold": threshold, "loads": loads, "runs": runs}


def load_table(report):
    lines = [
        "| 實作 | EP | N | 輪次 | 取樣數 | 1 分鐘負載中位數 | 最大值 | 外部 CPU 平均／最大核心數 | 覆蓋（s） | 觀察 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for row in report["loads"]:
        external = row["external"]
        mean, maximum = external["mean_cores"], external["max_cores"]
        cpu = "無法判定" if mean is None else f"{mean:.2f}／{maximum:.2f}"
        observation = {
            "high": "外部 CPU 超過門檻",
            "unverified": "未驗證",
        }.get(external["status"], "—")
        if row["tail"]:
            observation = "尾延遲待查" if observation == "—" else observation + "、尾延遲待查"
        lines.append(
            f"| {row['language']} | {row['ep']} | {row['n']} | {row['round']} | "
            f"{row['samples']} | {row['median']:.2f} | {row['maximum']:.2f} | {cpu} | "
            f"{external['coverage_seconds']:.2f}／{external['wall_seconds']:.2f} | {observation} |"
        )
    return "\n".join(lines) + "\n"


def render_cpu_audit(report, *, title):
    return f"## {title}\n\n{load_table(report)}"


def await_sequence(status):
    while not status.is_file() or not status.read_text().strip():
        sleep(15)
    if status.read_text().strip() != "0":
        raise RuntimeError("既有桌機佇列未成功結束")


def execute_plan(report, source, output, workspace, contexts, *, rust_binary=None):
    if output == source or output.is_relative_to(source) or source.is_relative_to(output):
        raise ValueError("重測目錄與原始結果目錄必須各自獨立")
    if not report["runs"]:
        print("沒有待重測的配對，未啟動容器。")
        return
    threshold = report["external_cores_threshold"]
    if threshold is not None and (not math.isfinite(threshold) or threshold <= 0):
        raise ValueError("外部 CPU 門檻須為正數")
    rust_hash = None
    if any(row["language"] == "rust" for row in report["runs"]):
        if rust_binary is None or not rust_binary.is_file():
            raise ValueError("Rust 重測須指定已驗證的時間標記執行檔")
        with rust_binary.open("rb") as worker:
            rust_hash = file_digest(worker, "sha256").hexdigest()
    with desktop.desktop_lock():
        output.mkdir(parents=True, exist_ok=True)
        for row in report["runs"]:
            step = desktop.Run(**{key: row[key] for key in ("language", "ep", "n", "round")})
            destination = output / step.name
            args = desktop.command(step, workspace / "data", workspace / "output/onnx",
                                   contexts, destination, nice=True, timed=True, rust_binary=rust_binary)
            desktop.run_measurement(step, args, destination, resume=True, require_window=True)
            path = destination / "result.json"
            result = json.loads(path.read_text())
            result["retest"] = {
                "reason": row["reason"], "external": summarize_external(result["host_samples"], threshold),
            }
            if step.language == "rust":
                result["retest"]["rust_worker_sha256"] = rust_hash
            desktop.write_json(path, result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--plan", required=True, type=Path)
    parser.add_argument("--external-cores", type=float,
                        help="有 CPU 計數器的區間內，外部 CPU 等效核心數的平均門檻")
    parser.add_argument("--run", action="store_true")
    parser.add_argument("--generate-plan", action="store_true", help="先由原始結果重新產生清單")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--workspace", type=Path)
    parser.add_argument("--contexts", type=Path)
    parser.add_argument("--after-success", type=Path)
    parser.add_argument("--rust-binary", type=Path, help="以唯讀掛載覆蓋原映像內的 Rust CLI")
    parser.add_argument("--only-run", help="只選取一個既定跑次，用於實機冒煙驗證")
    args = parser.parse_args()
    source = args.source.resolve()
    report = None
    if not args.run or args.generate_plan:
        if args.external_cores is not None and (not math.isfinite(args.external_cores) or args.external_cores <= 0):
            parser.error("外部 CPU 門檻須為正數")
        report = audit(source, args.external_cores)
        desktop.write_json(args.plan, report)
        title = "重測前的原始跑次 CPU 稽核" if args.run else "指定資料的 CPU 稽核"
        print(render_cpu_audit(report, title=title), end="", flush=True)
    if not args.run:
        return
    required = (args.after_success, args.output, args.workspace, args.contexts)
    if not all(required):
        parser.error("重測須指定既有佇列狀態檔、工作區、EPContext 與獨立輸出目錄")
    await_sequence(args.after_success)
    if report is None:
        report = json.loads(args.plan.read_text())
    if args.only_run:
        report["runs"] = [
            row for row in report["runs"]
            if desktop.Run(**{key: row[key] for key in ("language", "ep", "n", "round")}).name == args.only_run
        ]
        if len(report["runs"]) != 1:
            parser.error("指定的驗證跑次須在清單中且唯一")
    execute_plan(report, source, args.output.resolve(), args.workspace.resolve(), args.contexts.resolve(),
                 rust_binary=args.rust_binary.resolve() if args.rust_binary else None)
    if report["runs"]:
        steps = [
            desktop.Run(**{key: row[key] for key in ("language", "ep", "n", "round")})
            for row in report["runs"]
        ]
        observed = audit(args.output.resolve(), report["external_cores_threshold"], steps=steps)
        print(render_cpu_audit(observed, title="已完成的重測跑次 CPU 稽核"), end="", flush=True)


if __name__ == "__main__":
    main()
