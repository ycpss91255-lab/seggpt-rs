"""唯讀保存 Orin 的 jtop 及 nvpmodel 狀態。"""

import json
import subprocess
from pathlib import Path
import sys


def verify(snapshot, condition):
    if "NV Power Mode: MAXN" not in snapshot["nvpmodel"].splitlines():
        return False
    fans = snapshot["fan"].values()
    speeds = [speed for fan in fans for speed in fan["speed"]]
    if not speeds:
        return False
    if condition == "A":
        return not snapshot["jetson_clocks"] and all(fan["profile"] == "cool" for fan in fans)
    if condition == "B":
        return snapshot["jetson_clocks"] and all(speed >= 99 for speed in speeds)
    return False


def read_snapshot():
    from jtop import jtop

    with jtop() as jetson:
        return {
            "jetson_clocks": bool(jetson.jetson_clocks),
            "fan": dict(jetson.fan),
            "gpu": dict(jetson.gpu),
            "cpu": jetson.cpu,
            "emc": dict(jetson.memory)["EMC"],
            "temperature": jetson.temperature,
            "stats": jetson.stats,
            "nvpmodel": subprocess.check_output(["nvpmodel", "-q"], text=True),
        }


if __name__ == "__main__":
    condition, output = sys.argv[1:]
    snapshot = read_snapshot()
    target = Path(output)
    (target / "nvpmodel.txt").write_text(snapshot["nvpmodel"])
    (target / "jtop.json").write_text(json.dumps(snapshot, indent=2, default=str) + "\n")
    if not verify(snapshot, condition):
        sys.exit(f"Orin 狀態與條件 {condition} 不符")
