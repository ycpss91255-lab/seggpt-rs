"""以固定到達率或固定併發比較兩端 HTTP 服務。"""
import argparse
from dataclasses import dataclass
import json
import math
from pathlib import Path

from tools.attribution import desktop, desktop_report, round2_m6


@dataclass(frozen=True)
class Run(round2_m6.Run):
    host_network = True

    @property
    def setting(self):
        return self.ep, self.n, self.parallel, self.workers


def plan(parallels=(1, 2, 4, 8), workers=1):
    settings = [(ep, n, parallel)
                for ep in ("cuda", "tensorrt-context")
                for n in (1, 2)
                for parallel in parallels]
    result = []
    for repeat in (1, 2, 3):
        rotation = repeat - 1
        indices = list(range(rotation, len(settings))) + list(range(rotation))
        for index in indices:
            ep, n, parallel = settings[index]
            languages = ("python", "rust") if (repeat + index) % 2 else ("rust", "python")
            result.extend(Run(language, ep, n, parallel, repeat, workers) for language in languages)
    return result


def common_rate(completion_rates):
    if len(completion_rates) != 2 or not all(math.isfinite(r) and r > 0 for r in completion_rates):
        raise ValueError("both services must complete requests in the pilot")
    rate = round(min(completion_rates) * 0.8, 3)
    if rate <= 0:
        raise ValueError("共同速率不可為零")
    return rate


def freeze_rate(group, completion):
    rate = common_rate(completion)
    path = group / "offered-rate.json"
    data = {"requests_per_second": rate, "pilot_completion_rates": completion}
    if path.exists():
        if json.loads(path.read_text()) != data:
            raise ValueError("續跑 pilot 與既有共同速率紀錄不符")
    else:
        desktop.write_json(path, data)
    return rate


def summarize(directory):
    result = json.loads((directory / "result.json").read_text())
    rss = result["rss"]
    window = result.get("inference_window")
    if window:
        rss = [row for row in rss
               if window["start_unix_seconds"] <= row["unix"] < window["end_unix_seconds"]]
    if not rss:
        raise RuntimeError("process RSS unavailable")
    stats = result["minutes"][0]
    config = {key: result.get(key) for key in ("mode", "parallel", "workers", "rate", "duration_seconds")}
    dispatched = [0] * result.get("workers", 1)
    for row in result.get("samples", []):
        if row["status"] != "client-capacity":
            dispatched[row.get("worker", 0)] += 1
    return {**config, **stats, "dispatched_by_worker": dispatched,
            "error_rate": stats["errors"] / stats["offered"] if stats["offered"] else None,
            "rss_peak_kib": max(row["rss_kib"] for row in rss),
            "gpu": desktop_report.infer_gpu(directory)}


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("data", "models", "contexts", "output"):
        parser.add_argument(f"--{name}", required=True, type=lambda path: Path(path).resolve())
    parser.add_argument("--mode", choices=("fixed-rate", "fixed-concurrency"), default="fixed-rate")
    parser.add_argument("--workers", type=int, default=1, help="獨立 HTTP 服務程序數，每程序一個 session")
    parser.add_argument("--parallel", type=int, nargs="+", default=[1, 2, 4, 8])
    parser.add_argument("--rate", type=float, help="每秒到達數，省略時由兩端 pilot 決定共同速率")
    args = parser.parse_args(argv)
    if not 1 <= args.workers <= 65536 - round2_m6.BASE_PORT:
        parser.error("--workers 須為正整數且連接埠不得超過 65535")
    if min(args.parallel) <= 0 or len(set(args.parallel)) != len(args.parallel):
        parser.error("--parallel 需要不重複的正整數")
    if args.rate is not None and (args.mode != "fixed-rate" or not math.isfinite(args.rate) or args.rate <= 0):
        parser.error("--rate 僅限固定到達率模式，且須為有限正數")
    return args


def group_path(args, step):
    setting = args.mode if args.rate is None else f"fixed-rate-{args.rate}"
    return args.output / setting / f"{step.ep}-n{step.n}-p{step.parallel}-w{step.workers}"


def main():
    args = parse_args()

    def model(ep, n):
        return (args.contexts if ep == "tensorrt-context" else args.models) / f"seggpt_n{n}.onnx"

    rates = {}
    for step in plan(args.parallel, args.workers):
        ep, n, parallel, workers = step.setting
        group = group_path(args, step)
        if args.mode == "fixed-concurrency" or args.rate is not None:
            rates[step.setting] = args.rate
        elif step.setting not in rates:
            completion = []
            for language in ("python", "rust"):
                pilot = Run(language, ep, n, parallel, 0, workers)
                directory = group / "pilot" / language
                round2_m6.run_one(pilot, model(ep, n), round2_m6.request(args.data, n),
                                  directory, rate=6, duration=10)
                raw = json.loads((directory / "result.json").read_text())
                completion.append(raw["minutes"][0]["completed_per_second"])
            rates[step.setting] = freeze_rate(group, completion)
        directory = group / f"r{step.repeat}" / step.language
        round2_m6.run_one(step, model(ep, n), round2_m6.request(args.data, n), directory,
                          rate=rates[step.setting], duration=60)
        desktop.write_json(directory / "summary.json", summarize(directory))


if __name__ == "__main__":
    main()
