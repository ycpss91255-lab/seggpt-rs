"""比較同一張 PNG 的首次與重複解碼耗時。"""

import argparse
import json
from pathlib import Path
import subprocess
import sys
from time import perf_counter

from tools.attribution.dgx import telemetry


def measure(decode, clock=perf_counter):
    times = []
    for _ in range(31):
        start = clock()
        image = decode()
        times.append((clock() - start) * 1000)
        del image
    return times


def worker(path):
    import cv2
    import numpy as np

    data = np.frombuffer(path.read_bytes(), dtype=np.uint8)

    def decode():
        return cv2.cvtColor(cv2.imdecode(data, cv2.IMREAD_COLOR), cv2.COLOR_BGR2RGB)

    return measure(decode)


def benchmark(path, rust, cores):
    commands = {"python": [sys.executable, "-m", "tools.attribution.dgx.png", "--worker"],
                "rust": [str(rust), "--i35-worker", "--png"]}
    rows = []
    for pair in range(1, 11):
        for language in commands if pair % 2 else reversed(commands):
            command = ["taskset", "-c", cores, *commands[language], str(path)]
            times = json.loads(subprocess.check_output(command, text=True))
            if len(times) != 31:
                raise ValueError("PNG 解碼次數不符")
            rows.append({"pair": pair, "language": language, "decode_ms": times})
    return rows


def main():
    if sys.argv[1:2] == ["--worker"]:
        print(json.dumps(worker(Path(sys.argv[2]))))
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("data", type=Path)
    parser.add_argument("rust", type=Path)
    args = parser.parse_args()
    case = json.loads((args.data / "cases.json").read_text())[0]
    path = args.data / case["target"]
    with path.open("rb") as stream:
        if stream.read(8) != b"\x89PNG\r\n\x1a\n":
            raise ValueError("測試集目標影像必須為 PNG")
    cores = ",".join(map(str, sorted(telemetry.big_cores())))
    args.output.write_text(json.dumps(benchmark(path, args.rust, cores)) + "\n")


if __name__ == "__main__":
    main()
