"""量測空程序、直譯器與各匯入的啟動時間，作為冷啟動拆解的對照。"""

import argparse
import json
from pathlib import Path
import subprocess
import sys
from time import perf_counter

from tools.attribution.dgx import telemetry
from tools.attribution.dgx.protocol import rotated


def commands(binaries):
    imports = {name: [sys.executable, "-c", f"import {name}"] for name in ("numpy", "cv2", "onnxruntime")}
    return {"true": ["true"], "python": [sys.executable, "-c", "pass"], **imports,
            "rust": [str(binaries / "seggpt-http"), "--help"]}


def measure(selected, rounds, run, clock=perf_counter):
    report = {name: [] for name in selected}
    for pair in range(1, rounds + 1):
        for name in rotated(tuple(selected), pair):
            start = clock()
            run(selected[name])
            report[name].append((clock() - start) * 1000)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("binaries", type=Path)
    args = parser.parse_args()
    cores = ",".join(map(str, sorted(telemetry.big_cores())))

    def run(command):
        subprocess.run(["taskset", "-c", cores, *command], check=True, stdout=subprocess.DEVNULL)

    selected = commands(args.binaries)
    measure(selected, 1, run)
    args.output.write_text(json.dumps({"unit": "ms", "commands": measure(selected, 10, run)}) + "\n")


if __name__ == "__main__":
    main()
