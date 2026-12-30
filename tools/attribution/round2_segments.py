"""Run and summarize paired CUDA FP32, TF32 and TensorRT EPContext timing."""
import argparse
from datetime import datetime
import json
from pathlib import Path

from tools.attribution import desktop, sampling


# 新增 FP32 不改變既有 TF32 與 EPContext 的程序先後順序。
EPS = ("cuda-tf32", "tensorrt-context", "cuda")
PAIR_SECONDS = {1: 238, 2: 258, 4: 304, 8: 418}
METRICS = ("preprocess_ms", "session_ms", "postprocess_ms", "end_to_end_ms")


def plan():
    settings = [(ep, n) for ep in EPS for n in desktop.COUNTS]
    runs = []
    for repeat in range(1, 4):
        rotation = repeat - 1
        indices = list(range(rotation, len(settings))) + list(range(rotation))
        for index in indices:
            ep, n = settings[index]
            languages = ("python", "rust") if (repeat + index) % 2 else ("rust", "python")
            runs.extend((repeat, desktop.Run(language, ep, n, 0)) for language in languages)
    return runs


def summarize(results):
    report = []
    for ep in EPS:
        for n in desktop.COUNTS:
            intervals = {}
            for metric in METRICS:
                for percentile in ("p50_ms", "p90_ms", "p99_ms"):
                    pairs = [
                        tuple(results[ep, n, repeat, language][metric][percentile]
                              for language in ("python", "rust"))
                        for repeat in range(1, 4)
                    ]
                    intervals[f"{metric}/{percentile}"] = {
                        "python_rust_ms": pairs,
                        "rust_minus_python_ms": sampling.paired_median_ci(pairs),
                    }
            report.append({"ep": ep, "n": n, "metrics": intervals})
    return report


def read_pair(paths):
    try:
        rows = [json.loads((path / "result.json").read_text()) for path in paths]
        for row in rows:
            window = row["inference_window"]
            if (not desktop.completed_result(row) or window["inferences"] != 100 or
                    not window["start_unix_seconds"] < window["end_unix_seconds"]):
                return None
            for metric in METRICS:
                if len(row["statistics"][metric]["samples_ms"]) != 100:
                    return None
        first, second = [row["inference_window"] for row in rows]
        if first["end_unix_seconds"] > second["start_unix_seconds"]:
            return None
        dates = {datetime.fromtimestamp(w[field], desktop.TAIPEI).date()
                 for w in (first, second) for field in ("start_unix_seconds", "end_unix_seconds")}
        if len(dates) != 1:
            return None
        return [row["statistics"] for row in rows]
    except (FileNotFoundError, KeyError, TypeError, ValueError, OverflowError):
        return None


def run_pair(args, repeat, steps):
    paths = [args.output / f"r{repeat}" / step.name for step in steps]
    complete = read_pair(paths)
    if complete is not None:
        return complete
    budget = PAIR_SECONDS[steps[0].n]

    def work():
        day = desktop.clock().date()
        paths[0].parent.mkdir(parents=True, exist_ok=True)
        if any(path.exists() for path in paths):
            desktop.archive_cell(paths, "incomplete-pair")
        try:
            for index, (step, path) in enumerate(zip(steps, paths)):
                remaining = budget if index == 0 else budget // 2
                if index:
                    desktop.qualify(remaining, 8)
                    if desktop.clock().date() != day:
                        raise desktop.WindowClosed("配對跨日")
                command = desktop.command(
                    step, args.data, args.models, args.contexts, path,
                    nice=True, timed=True, rust_binary=args.rust_binary,
                )
                print(f"r{repeat} {step.name} 剩餘預算 {remaining}s", flush=True)
                desktop.execute(step, command, path, require_window=True, qualified_budget=remaining)
        except desktop.HostMemoryPressure as error:
            raise desktop.WindowClosed("記憶體壓力，重跑整對") from error
        result = read_pair(paths)
        if result is None:
            desktop.archive_cell(paths, "invalid-pair")
            raise ValueError("分段計時須為同日相鄰的兩個完整程序")
        return result

    return desktop.run_cell(budget, work, start_gib=8,
                            retry=lambda: desktop.archive_cell(paths, "retry-pair"))


def run(args):
    results = {}
    jobs = plan()
    for (repeat, first), (_, second) in zip(jobs[::2], jobs[1::2]):
        steps = (first, second)
        for step, statistics in zip(steps, run_pair(args, repeat, steps)):
            results[step.ep, step.n, repeat, step.language] = statistics
    desktop.write_json(args.output / "summary.json", summarize(results))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("data", "models", "contexts", "output", "rust-binary"):
        parser.add_argument(f"--{name}", type=lambda path: Path(path).resolve())
    parser.add_argument("--run", action="store_true")
    args = parser.parse_args()
    if args.run:
        if not all((args.data, args.models, args.contexts, args.output, args.rust_binary)):
            parser.error("--run requires data, models, contexts, output and rust-binary")
        if not args.rust_binary.is_file():
            parser.error("--rust-binary must be the verified segmented CLI")
        run(args)
    else:
        for repeat, step in plan():
            print(repeat, step.name)


if __name__ == "__main__":
    main()
