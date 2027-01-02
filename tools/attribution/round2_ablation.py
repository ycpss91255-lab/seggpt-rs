"""Measure Python preprocessing variants while preserving the engine input contract."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

VARIANTS = ("baseline", "allocator", "preallocated", "blob", "allocator-preallocated", "allocator-blob")


def plan():
    return [
        (repeat, n, VARIANTS[(index + repeat - 1) % len(VARIANTS)])
        for repeat in range(1, 4)
        for n in (1, 2, 4, 8)
        for index in range(len(VARIANTS))
    ]


def allocator(variant):
    if variant.startswith("allocator"):
        return {"MALLOC_MMAP_THRESHOLD_": "131072", "MALLOC_TRIM_THRESHOLD_": "131072"}
    return {}


def mismatches(reference, candidate):
    return [
        key for key, expected in reference.items()
        if key not in candidate or expected.dtype != candidate[key].dtype
        or expected.shape != candidate[key].shape or expected.tobytes() != candidate[key].tobytes()
    ] + sorted(candidate.keys() - reference.keys())


def decompose(values, rust):
    # 先改 allocator，再改寫法。剩餘差包含兩套實作與批次差異。
    baseline, allocator_only = values["baseline"], values["allocator"]
    parts = {}
    for name in ("preallocated", "blob"):
        alone, combined = values[name], values["allocator-" + name]
        if None in (baseline, allocator_only, alone, combined, rust):
            parts[name] = None
            continue
        parts[name] = {
            "allocator_ms": baseline - allocator_only,
            "implementation_ms": allocator_only - combined,
            "remaining_ms": combined - rust,
            "implementation_alone_ms": baseline - alone,
            "interaction_ms": (allocator_only - combined) - (baseline - alone),
            "total_ms": baseline - rust,
        }
    return parts


def summarize(output):
    from tools.attribution import desktop
    rows = []
    for repeat in range(1, 4):
        for n in desktop.COUNTS:
            values = {}
            for variant in VARIANTS:
                target = output / f"r{repeat}" / f"{variant}-n{n}"
                status = json.loads((target / "complete.json").read_text())
                if status["different_inputs"]:
                    values[variant] = None
                    continue
                raw = json.loads((target / f"sweep-n{n}/latency.json").read_text())
                samples = raw["preprocess_ms"]
                if len(samples) != 100:
                    raise ValueError("前處理樣本數不足")
                values[variant] = desktop.latency(samples)["p50_ms"]
            name = desktop.Run("rust", "cuda", n, 0).name
            file = output.parent / "segments" / f"r{repeat}" / name / "result.json"
            data = json.loads(file.read_text())
            samples = data["statistics"]["preprocess_ms"]["samples_ms"]
            if len(samples) != 100:
                raise ValueError("Rust FP32 前處理樣本數不足")
            rust = desktop.latency(samples)["p50_ms"]
            rows.append({"repeat": repeat, "n": n, "python_p50_ms": values,
                         "rust_segment_p50_ms": rust, "parts": decompose(values, rust)})
    return rows


def optimized(common, variant):
    import cv2
    import numpy as np

    def inputs(target, refs, masks, side=common.SIDE):
        target, refs, masks = common.resized(target, refs, masks, side)

        def normalize(tensor):
            np.divide(tensor, np.float32(255), out=tensor)
            np.subtract(tensor, common.MEAN.reshape(1, 3, 1, 1), out=tensor)
            np.divide(tensor, common.STD.reshape(1, 3, 1, 1), out=tensor)
            return tensor

        if variant.endswith("blob"):
            rgb_pairs = [np.concatenate((ref, target)) for ref in refs]
            mask_pairs = [np.repeat(np.concatenate((mask, np.zeros_like(mask)))[..., None],
                                    3, axis=-1) for mask in masks]
            return {"images": normalize(cv2.dnn.blobFromImages(rgb_pairs)),
                    "masks": normalize(cv2.dnn.blobFromImages(mask_pairs))}
        images = np.empty((len(refs), 3, 2 * side, side), dtype=np.float32)
        labels = np.zeros_like(images)
        for index, (ref, mask) in enumerate(zip(refs, masks)):
            images[index, :, :side] = ref.transpose(2, 0, 1)
            images[index, :, side:] = target.transpose(2, 0, 1)
            labels[index, :, :side] = mask
        return {"images": normalize(images), "masks": normalize(labels)}

    return inputs


def worker(variant, n):
    from tools.attribution import inference
    from tools.onnx_export import common

    baseline = common.inputs
    candidate = optimized(common, variant) if variant not in {"baseline", "allocator"} else baseline
    case, = inference.select_cases(common.cases(), n)
    decoded = common.load(case)
    differences = mismatches(baseline(*decoded), candidate(*decoded))
    Path("/output/input-parity.json").write_text(json.dumps({
        "variant": variant, "n": n, "different_inputs": differences,
        "allocator": {key: os.getenv(key) for key in ("MALLOC_MMAP_THRESHOLD_", "MALLOC_TRIM_THRESHOLD_")},
    }) + "\n")
    if differences:
        return
    common.inputs = candidate
    inference.main()


def main():
    if "--worker" in sys.argv:
        start = sys.argv.index("--worker")
        variant, n = sys.argv[start + 1:start + 3]
        del sys.argv[start:start + 3]
        worker(variant, int(n))
        return
    from tools.attribution import desktop

    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("data", "models", "output"):
        parser.add_argument(f"--{name}", required=True, type=lambda path: Path(path).resolve())
    args = parser.parse_args()
    script = Path(__file__).resolve()
    for repeat, n, variant in plan():
        destination = args.output / f"r{repeat}" / f"{variant}-n{n}"
        if (destination / "complete.json").is_file():
            continue

        def work():
            destination.mkdir(parents=True, exist_ok=True)
            step = desktop.Run("python", "cuda", n, 0)
            command = desktop.command(step, args.data, args.models, args.models, destination, nice=True, timed=True)
            command[2:2] = ["--label", "seggpt.local=i31", "-v", f"{script}:/round2_ablation.py:ro"]
            for key, value in allocator(variant).items():
                command[2:2] = ["-e", f"{key}={value}"]
            module = command.index("-m")
            command[module:module + 2] = ["/round2_ablation.py", "--worker", variant, str(n)]
            with (destination / "container.log").open("w") as log:
                desktop.run_container(command, stdout=log, stderr=subprocess.STDOUT, timeout=600, check=True)
            status = json.loads((destination / "input-parity.json").read_text())
            for key, value in allocator(variant).items():
                if status["allocator"].get(key) != value:
                    raise ValueError("allocator 門檻未生效")
            if not status["different_inputs"]:
                result = json.loads((destination / f"sweep-n{n}" / "latency.json").read_text())
                if len(result["preprocess_ms"]) != 100:
                    raise ValueError("expected 100 preprocessing samples")
            desktop.write_json(destination / "complete.json", status)

        desktop.run_cell(690, work, retry=lambda: desktop.archive_cell([destination], "window"))
    desktop.write_json(args.output / "summary.json", summarize(args.output))


if __name__ == "__main__":
    main()
