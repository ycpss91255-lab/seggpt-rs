"""Run and summarize paired TF32 and TensorRT EPContext timing."""
import argparse
import json
from pathlib import Path

from tools.attribution import desktop, sampling


def plan():
    settings = [(ep, n) for ep in desktop.EPS[1:] for n in desktop.COUNTS]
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
    metrics = ("preprocess_ms", "session_ms", "postprocess_ms", "end_to_end_ms")
    report = []
    for ep in desktop.EPS[1:]:
        for n in desktop.COUNTS:
            intervals = {}
            for metric in metrics:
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


def run(args):
    results = {}
    with desktop.desktop_lock():
        for repeat, step in plan():
            destination = args.output / f"r{repeat}" / step.name
            destination.parent.mkdir(parents=True, exist_ok=True)
            command = desktop.command(
                step, args.data, args.models, args.contexts, destination,
                nice=True, timed=True, rust_binary=args.rust_binary,
            )
            command[2:2] = ["--label", "seggpt.local=i31"]
            desktop.run_measurement(step, command, destination, resume=True, require_window=True)
            statistics = json.loads((destination / "result.json").read_text())["statistics"]
            for metric in ("preprocess_ms", "session_ms", "postprocess_ms", "end_to_end_ms"):
                series = statistics[metric]["samples_ms"]
                if len(series) != 100:
                    raise ValueError(f"{step.name} r{repeat} {metric} must have 100 samples")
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
