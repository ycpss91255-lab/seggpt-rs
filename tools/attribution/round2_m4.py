"""Paired CPU ORT measurements with explicitly matched session threads."""
import argparse
import json
from pathlib import Path
import subprocess

from tools.attribution import desktop


def plan():
    return [(repeat, desktop.Run(language, "cpu", n, 0))
            for repeat in range(1, 4)
            for n in (1, 2)
            for language in (("python", "rust") if (repeat + n) % 2 == 0 else ("rust", "python"))]


def command(step, data, models, output, binary, threads):
    args = desktop.command(step, data, models, models, output,
                           nice=True, timed=True, rust_binary=binary)
    # 桌機去掉 /dev/dxg 與 WSL 掛載；Jetson 只去掉 CDI GPU。
    device = args.index("--device")
    args[device:device + (2 if desktop.HOST == "jetson" else 4)] = []
    args[2:2] = ["--label", "seggpt.local=i31"]
    if step.language == "python":
        args.extend(["--threads", str(threads)])
    else:
        args[2:2] = ["-e", f"SEGGPT_CPU_INTRA_THREADS={threads}", "-e", "SEGGPT_MEMORY_EXPERIMENT=baseline"]
    return args


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("data", "models", "output", "rust-binary"):
        parser.add_argument(f"--{name}", required=True, type=lambda path: Path(path).resolve())
    parser.add_argument("--threads", type=int, default=4)
    args = parser.parse_args()
    if args.threads < 1:
        parser.error("--threads must be positive")
    for repeat, step in plan():
        target = args.output / f"r{repeat}" / step.name
        if (target / "result.json").is_file():
            continue

        def work():
            target.mkdir(parents=True, exist_ok=True)
            with (target / "container.log").open("w") as log:
                desktop.run_container(command(step, args.data, args.models, target, args.rust_binary, args.threads),
                               stdout=log, stderr=subprocess.STDOUT, check=True, timeout=1800)
            raw = json.loads((target / f"sweep-n{step.n}" / "latency.json").read_text())
            if any(len(raw[key]) != 100 for key in ("end_to_end_ms", "session_ms")):
                raise ValueError("expected 100 CPU samples")
            desktop.write_json(target / "result.json", {
                "intra_threads": args.threads, "inter_threads": 1, "warmup": 5,
                "end_to_end_ms": desktop.latency(raw["end_to_end_ms"]),
                "session_ms": desktop.latency(raw["session_ms"]),
            })

        desktop.run_cell(1890, work, retry=lambda: desktop.archive_cell([target], "window"))


if __name__ == "__main__":
    main()
