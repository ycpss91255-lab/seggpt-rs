"""比較 Rust ORT、Python ORT 和 #35 的 PyTorch 基準。"""

import argparse
import json
from pathlib import Path
from statistics import median
import os

import cv2
import numpy as np

ROOT = Path("/ws")
DATA = ROOT / "data/testset"
OUTPUT = ROOT / "output"
ROUNDS = tuple(sorted(Path(os.environ["SEGGPT_BENCH_ROUNDS"]).glob("round-*"))) if "SEGGPT_BENCH_ROUNDS" in os.environ else ()
SIDE = 448
BASE = "torch-fp32"
VARIANTS = (BASE, "torch-tf32", "ort-py", "rust-cuda", "rust-cuda-tf32", "rust-tensorrt")
SIZES = (1, 2, 4, 8)
THRESHOLD = 0.999


def iou(left, right):
    union = np.count_nonzero(left | right)
    return float(np.count_nonzero(left & right) / union) if union else 1.0


def mask_metrics(mask, base):
    if mask.shape != base.shape:
        raise ValueError(f"mask 尺寸不同：{mask.shape} != {base.shape}")
    agreement = float(np.mean(mask == base))
    return {"agreement": agreement, "agreement_pass": agreement >= THRESHOLD,
            "iou_fp32": iou(mask, base)}


def preproc_difference(actual, expected):
    if actual.shape != expected.shape:
        raise ValueError(f"前處理尺寸不同：{actual.shape} != {expected.shape}")
    differs = actual != expected
    return int(np.count_nonzero(differs.any(axis=-1) if differs.ndim == 3 else differs))


def read_image(path, mode=cv2.IMREAD_GRAYSCALE):
    array = cv2.imread(str(path), mode)
    if array is None:
        raise ValueError(f"無法讀取 {path}")
    return array


def expected_preproc(case):
    def rgb(name):
        pixels = read_image(DATA / name, cv2.IMREAD_COLOR)
        return cv2.resize(pixels[:, :, ::-1], (SIDE, SIDE), interpolation=cv2.INTER_LINEAR)

    expected = {"target.rgb": rgb(case["target"])}
    for index, ref in enumerate(case["refs"]):
        binary = (read_image(DATA / ref["mask"]) > 0).astype(np.uint8) * 255
        expected[f"ref-{index}.rgb"] = rgb(ref["image"])
        expected[f"mask-{index}.u8"] = cv2.resize(
            binary, (SIDE, SIDE), interpolation=cv2.INTER_NEAREST,
        )
    return expected


def compare_preproc(path, expected):
    return {
        name: preproc_difference(np.fromfile(path / name, dtype=np.uint8).reshape(array.shape), array)
        for name, array in expected.items()
    }


def result_path(variant, case_id):
    return (ROUNDS[0] if ROUNDS else OUTPUT) / variant / case_id


def load_result(variant, case_id):
    root = result_path(variant, case_id)
    latency_path = root / "latency.json"
    if not latency_path.is_file():
        return None
    mask = read_image(root / "mask.png") > 0
    pred = np.fromfile(root / "pred.f32", dtype="<f4").reshape(3, SIDE, SIDE)
    if not np.isfinite(pred).all():
        raise ValueError(f"{root} 的預測含非有限值")
    paths = [round_dir / variant / case_id / "latency.json" for round_dir in ROUNDS] or [latency_path]
    timing = {}
    for path in paths:
        samples = json.loads(path.read_text())
        required = {"end_to_end_ms"}
        if variant.startswith("rust-"):
            required.add("session_ms")
        # The standalone FP32 generator records one end-to-end measurement.
        sample_counts = (1, 10) if variant == BASE and not ROUNDS and samples.keys() == required else (10,)
        if not required <= samples.keys() or (timing and timing.keys() != samples.keys()) or any(
            len(values) not in sample_counts or not np.isfinite(values).all() or min(values) <= 0
            for values in samples.values()
        ):
            raise ValueError(f"{path} 的計時樣本無效")
        for key, values in samples.items():
            timing.setdefault(key, []).extend(values)
    return mask, pred, timing


def latency_stats(timing):
    return {
        "p10_ms": {key: float(np.percentile(values, 10)) for key, values in timing.items()},
        "median_ms": {key: median(values) for key, values in timing.items()},
        "p90_ms": {key: float(np.percentile(values, 90)) for key, values in timing.items()},
    }


def case_metrics(case, missing, variants):
    case_id = case["id"]
    base = load_result(BASE, case_id)
    if base is None:
        raise FileNotFoundError(f"缺少 FP32 參考結果 {case_id}")
    gt = read_image(DATA / case["gt"]) > 0
    report = {}
    expected = expected_preproc(case)
    for variant in variants:
        result = base if variant == BASE else load_result(variant, case_id)
        if result is None:
            missing[variant].append(case_id)
            continue
        mask, pred, timing = result
        aligned = mask
        if mask.shape != gt.shape:
            aligned = cv2.resize(mask.astype(np.uint8), gt.shape[::-1],
                                 interpolation=cv2.INTER_NEAREST) > 0
        delta = np.abs(pred - base[1])
        row = {
            **mask_metrics(mask, base[0]),
            "iou_gt": iou(aligned, gt),
            "pred_max_abs": float(delta.max()),
            "pred_mean_abs": float(delta.mean(dtype=np.float64)),
            "latency_ms": timing,
            **latency_stats(timing),
        }
        if variant.startswith("rust-"):
            counts = compare_preproc(result_path(variant, case_id), expected)
            row["preproc_diff_pixels"] = counts
            row["preproc_exact"] = not any(counts.values())
        report[variant] = row
    return {"n": len(case["refs"]), "variants": report}


def aggregate(rows):
    timing = {}
    for row in rows:
        for key, samples in row["latency_ms"].items():
            timing.setdefault(key, []).extend(samples)
    preproc = [row["preproc_exact"] for row in rows if "preproc_exact" in row]
    return {
        "count": len(rows),
        "agreement_pass_count": sum(row["agreement_pass"] for row in rows),
        "agreement_min": min(row["agreement"] for row in rows),
        "iou_fp32_mean": float(np.mean([row["iou_fp32"] for row in rows])),
        "iou_gt_mean": float(np.mean([row["iou_gt"] for row in rows])),
        "pred_max_abs": max(row["pred_max_abs"] for row in rows),
        "pred_mean_abs": float(np.mean([row["pred_mean_abs"] for row in rows])),
        "preproc_exact_count": sum(preproc) if preproc else None,
        **latency_stats(timing),
    }


def fmt(value):
    return f"{value:.8g}" if value is not None else "—"


def timing_cells(row):
    def cell(key):
        if key not in row["median_ms"]:
            return "—"
        return " / ".join(fmt(row[stat][key]) for stat in ("median_ms", "p10_ms", "p90_ms"))

    return " | ".join(cell(key) for key in ("session_ms", "prompt_ms", "end_to_end_ms"))


def markdown(report):
    lines = [
        "# SegGPT Rust 推論比對", "",
        "延遲單位為 ms。各案例暖機 3 次後量測 10 次。各欄為中位數 / p10 / p90，使用同組全部樣本。",
        "一致率門檻為 0.999。hmbb 的 GT 尺寸若與預測不同，先用最近鄰對齊。", "",
        "| N | 變體 | 案例 | 最低一致率 | 達標數 | 對 FP32 平均 IoU | 對 GT 平均 IoU | raw 最大差 | raw 平均差 | 前處理一致數 | session.run | Torch prompt | 端到端 |",
        "|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for n, variants in report["groups"].items():
        for variant, row in variants.items():
            cells = [n, variant] + [fmt(row[key]) for key in (
                "count", "agreement_min", "agreement_pass_count", "iou_fp32_mean",
                "iou_gt_mean", "pred_max_abs", "pred_mean_abs", "preproc_exact_count",
            )]
            lines.append("| " + " | ".join(cells) + f" | {timing_cells(row)} |")
    if report["hmbb"]:
        lines.extend(["", "## hmbb 的 GT IoU", ""])
        for variant, row in report["hmbb"].items():
            lines.append(f"- {variant} {fmt(row['iou_gt'])}（{'通過' if row['iou_gt'] > 0.9 else '未通過'} > 0.9）")
    if report["sweep"]:
        lines.extend([
            "", "## Prompt 數量 sweep", "",
            "| N | 變體 | session.run | Torch prompt | 端到端 |",
            "|---:|---|---:|---:|---:|",
        ])
        for n, variants in report["sweep"].items():
            for variant, row in variants.items():
                lines.append(f"| {n} | {variant} | {timing_cells(row)} |")
    if report["missing"]:
        lines.extend(["", "## 缺少的結果", ""])
        for variant, case_ids in report["missing"].items():
            lines.append(f"- {variant} 缺少 {len(case_ids)} 個結果。")
    lines.extend(["", "逐案例數值、缺少的案例 ID 與全部延遲樣本見 [summary.json](summary.json)。"])
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cpu", action="store_true", help="比對 CPU 與既有 CUDA FP32 的驗收案例")
    parser.add_argument("--case", help="在 CPU 驗收中只比對指定案例")
    args = parser.parse_args(argv)
    if args.case is not None and not args.cpu:
        parser.error("--case 需要 --cpu")
    variants = (BASE, "rust-cuda", "rust-cpu") if args.cpu else VARIANTS
    if "SEGGPT_BENCH_ROUNDS" in os.environ and len(ROUNDS) < 3:
        raise ValueError("交錯量測至少需要 3 輪")
    cases = json.loads((DATA / "cases.json").read_text())
    if args.case is not None:
        cases = [case for case in cases if case["id"] == args.case]
        if not cases:
            parser.error(f"找不到測試案例 {args.case}")
    missing = {variant: [] for variant in variants}
    rows = {case["id"]: case_metrics(case, missing, variants) for case in cases}
    if args.cpu and missing["rust-cpu"]:
        raise FileNotFoundError(f"缺少 rust-cpu 結果：{', '.join(missing['rust-cpu'])}")
    groups = {}
    for n in sorted({row["n"] for row in rows.values()}):
        groups[str(n)] = {}
        for variant in variants:
            selected = [row["variants"][variant] for row in rows.values()
                        if row["n"] == n and variant in row["variants"]]
            if selected:
                groups[str(n)][variant] = aggregate(selected)

    sweep = {}
    for n in (() if args.cpu else SIZES):
        case_id = f"sweep-n{n}"
        sweep_variants = {}
        for variant in variants:
            result = load_result(variant, case_id)
            if result is None:
                missing[variant].append(case_id)
                continue
            latency = result[2]
            sweep_variants[variant] = {"latency_ms": latency,
                                       **latency_stats(latency)}
        sweep[str(n)] = sweep_variants

    report = {
        "agreement_threshold": THRESHOLD,
        "latency_rounds": len(ROUNDS) or 1,
        "cases": rows, "groups": groups, "hmbb": rows.get("hmbb", {}).get("variants", {}), "sweep": sweep,
        "missing": {variant: ids for variant, ids in missing.items() if ids},
    }
    directory = OUTPUT / ("rust-cpu-compare" if args.cpu else "rust-compare")
    if args.case is not None:
        directory /= args.case
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "summary.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    (directory / "summary.md").write_text(markdown(report))

    if args.cpu:
        failures = [
            f"{case_id}: {result['agreement']}"
            for case_id, row in rows.items()
            for variant, result in row["variants"].items()
            if variant == "rust-cpu" and not result["agreement_pass"]
        ]
        if failures:
            raise SystemExit(f"rust-cpu 像素一致率低於 {THRESHOLD}：\n" + "\n".join(failures))


if __name__ == "__main__":
    main()
