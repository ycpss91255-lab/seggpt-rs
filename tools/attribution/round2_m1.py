"""Compare CUDA and TensorRT HTTP services at matched open-loop offered rates."""
import argparse
from dataclasses import dataclass
import json
from pathlib import Path

from tools.attribution import desktop, desktop_report, round2_m6


@dataclass(frozen=True)
class Run(round2_m6.Run):
    @property
    def setting(self):
        return self.ep, self.n, self.parallel


def plan():
    settings = [(ep, n, parallel)
                for ep in ("cuda", "tensorrt-context")
                for n in (1, 2)
                for parallel in (1, 2, 4, 8)]
    result = []
    for repeat in (1, 2, 3):
        rotation = repeat - 1
        indices = list(range(rotation, len(settings))) + list(range(rotation))
        for index in indices:
            ep, n, parallel = settings[index]
            languages = ("python", "rust") if (repeat + index) % 2 else ("rust", "python")
            result.extend(Run(language, ep, n, parallel, repeat) for language in languages)
    return result


def common_rate(completion_rates):
    if len(completion_rates) != 2 or min(completion_rates) <= 0:
        raise ValueError("both services must complete requests in the pilot")
    return round(min(completion_rates) * 0.8, 3)


def summarize(directory):
    result = json.loads((directory / "result.json").read_text())
    if not result["rss"]:
        raise RuntimeError("process RSS unavailable")
    stats = result["minutes"][0]
    return {**stats, "error_rate": stats["errors"] / stats["offered"],
            "rss_peak_kib": max(row["rss_kib"] for row in result["rss"]),
            "gpu": desktop_report.infer_gpu(directory)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("data", "models", "contexts", "output"):
        parser.add_argument(f"--{name}", required=True, type=lambda path: Path(path).resolve())
    args = parser.parse_args()

    def model(ep, n):
        return (args.contexts if ep == "tensorrt-context" else args.models) / f"seggpt_n{n}.onnx"

    with desktop.desktop_lock():
        rates = {}
        for step in plan():
            ep, n, parallel = step.setting
            group = args.output / f"{ep}-n{n}-p{parallel}"
            if step.setting not in rates:
                completion = []
                for language in ("python", "rust"):
                    pilot = Run(language, ep, n, parallel, 0)
                    directory = group / "pilot" / language
                    round2_m6.run_one(pilot, model(ep, n), round2_m6.request(args.data, n),
                                      directory, rate=6, duration=10)
                    raw = json.loads((directory / "result.json").read_text())
                    completion.append(raw["minutes"][0]["completed_per_second"])
                rates[step.setting] = common_rate(completion)
                desktop.write_json(group / "offered-rate.json", {
                    "requests_per_second": rates[step.setting], "pilot_completion_rates": completion,
                })
            directory = group / f"r{step.repeat}" / step.language
            round2_m6.run_one(step, model(ep, n), round2_m6.request(args.data, n), directory,
                              rate=rates[step.setting], duration=60)
            desktop.write_json(directory / "summary.json", summarize(directory))


if __name__ == "__main__":
    main()
