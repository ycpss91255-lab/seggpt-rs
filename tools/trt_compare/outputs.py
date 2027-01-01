"""以同一份固定輸入比較四個 N=1 engine 的輸出，確認精度設定確實生效。"""

import argparse
from array import array
from itertools import combinations
import json
from pathlib import Path
from random import Random
import subprocess

from tools.trt_compare.protocol import IMAGES, RUN_FLAGS
from tools.trt_compare.runner import Config, measurement_lock


INPUT_SIZE = 3 * 896 * 448
OUTPUT_SIZE = 3 * 448 * 448


def write_inputs(directory):
    random = Random(47)
    for name in ("images", "masks"):
        values = array("f", (random.gauss(0, 1) for _ in range(INPUT_SIZE)))
        (directory / f"{name}.bin").write_bytes(values.tobytes())


def flatten(value):
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, list):
        for item in value:
            yield from flatten(item)
    elif not isinstance(value, str):
        yield float(value)


def tensor(exported, size):
    """trtexec 的 JSON 版面隨版本而異，只取數值並核對數量。"""
    values = list(flatten(exported))
    if len(values) != size:
        raise ValueError(f"輸出應有 {size} 個數值，實際為 {len(values)}")
    return values


def compare(tensors):
    result = {}
    for (left, a), (right, b) in combinations(tensors.items(), 2):
        differences = [abs(x - y) for x, y in zip(a, b, strict=True)]
        result[f"{left} vs {right}"] = {
            "max_abs": max(differences), "mean_abs": sum(differences) / len(differences)}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True, help="Jetson 工作區根目錄")
    root = parser.parse_args().workspace.resolve()
    engine, directory = root / "i47/engine", root / "i47/outputs"
    directory.mkdir(parents=True, exist_ok=True)
    config = Config(onnx=root, engine=engine, raw=directory,
                    lock=root / "cache/measure.lock", owner=root / "cache/measure.owner")
    names = [(version, version + suffix) for version in IMAGES for suffix in ("", "-tf32")]
    if missing := [item for item in names if not (directory / f"{item[1]}.json").is_file()]:
        write_inputs(directory)
        with measurement_lock(config, 300):
            for version, name in missing:
                subprocess.run([
                    "docker", "run", "--rm", "--name", f"i47-output-{name}", "--network", "none",
                    "--device", "nvidia.com/gpu=all", "-v", f"{engine}:/engine:ro",
                    "-v", f"{directory}:/w", "--entrypoint", "trtexec", IMAGES[version],
                    f"--loadEngine=/engine/{name}-n1.plan",
                    "--loadInputs=images:/w/images.bin,masks:/w/masks.bin",
                    "--iterations=1", "--duration=0", "--warmUp=0",
                    f"--exportOutput=/w/{name}.json", *RUN_FLAGS[version],
                ], check=True)
    tensors = {name: tensor(json.loads((directory / f"{name}.json").read_text()), OUTPUT_SIZE)
               for _, name in names}
    report = json.dumps(compare(tensors), indent=2)
    (directory / "outputs.json").write_text(report + "\n")
    print(report)


if __name__ == "__main__":
    main()
