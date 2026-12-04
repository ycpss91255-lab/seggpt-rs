"""彙整 Jetson Rust 推論的逐案遮罩與計時。"""

import argparse
import json
import math
from collections import defaultdict
from pathlib import Path
from statistics import median


def summarize(rows):
    groups = defaultdict(list)
    for row in rows:
        groups[row["n"]].append(row)
    return {
        n: {
            "cases": len(group),
            "passing": sum(row["agreement"] >= 0.999 for row in group),
            "min_agreement": min(row["agreement"] for row in group),
            "median_ms": median(sample for row in group for sample in row["end_to_end_ms"]),
        }
        for n, group in sorted(groups.items())
    }


def read_mask(path):
    import numpy as np
    from PIL import Image

    with Image.open(path) as image:
        return np.asarray(image.convert("L")) > 0


def read_case(case, reference, output):
    case_id = case["id"]
    actual = read_mask(output / case_id / "mask.png")
    expected = read_mask(reference / case_id / "mask.png")
    if actual.shape != expected.shape:
        raise ValueError(f"{case_id} 的遮罩尺寸不一致")
    timings = json.loads((output / case_id / "latency.json").read_text())
    samples = timings["end_to_end_ms"]
    if len(samples) != 10 or any(not math.isfinite(sample) or sample <= 0 for sample in samples):
        raise ValueError(f"{case_id} 的端到端延遲樣本無效")
    return {
        "id": case_id,
        "n": len(case["refs"]),
        "agreement": float((actual == expected).mean()),
        "end_to_end_ms": samples,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cases", type=Path)
    parser.add_argument("reference", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    cases = json.loads(args.cases.read_text())
    rows = [read_case(case, args.reference, args.output) for case in cases]
    print(json.dumps({"groups": summarize(rows), "cases": rows}, indent=2))


if __name__ == "__main__":
    main()
