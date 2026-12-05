"""產生逐案例驗收資料與延遲摘要。"""
import argparse
import json
from pathlib import Path
from statistics import median

import cv2
import numpy as np

from common import DATA, OUTPUT, SIDE, cases, load, read_image, resized, write_json

VARIANTS = ("torch-fp32", "torch-tf32", "ort-py", "rust-cuda", "rust-cuda-tf32", "rust-tensorrt")


def require_same_shape(a, b):
    if a.shape != b.shape:
        raise ValueError(f"陣列尺寸不同：{a.shape} 與 {b.shape}")


def agreement(a, b):
    require_same_shape(a, b)
    return float(np.mean(a == b))


def prediction_error(a, b):
    require_same_shape(a, b)
    delta = np.abs(a - b)
    return float(delta.max()), float(delta.mean(dtype=np.float64))


def iou(a, b):
    require_same_shape(a, b)
    union = np.count_nonzero(a | b)
    return float(np.count_nonzero(a & b) / union) if union else 1.0


def difference(a, b):
    unequal = a != b
    if unequal.ndim == 3:
        unequal = unequal.any(axis=2)
    return int(np.count_nonzero(unequal))


def check_preproc(path, expected):
    target, refs, masks = expected
    raw = [("target.rgb", target)]
    for i, (ref, mask) in enumerate(zip(refs, masks)):
        raw.extend([(f"ref-{i}.rgb", ref), (f"mask-{i}.u8", mask)])
    if any((path / name).exists() for name, _ in raw):
        if not all((path / name).exists() for name, _ in raw):
            return None
        return {
            name: difference(np.fromfile(path / name, dtype=np.uint8).reshape(reference.shape),
                             reference)
            for name, reference in raw
        }

    files = [("target-resized.png", target, True)]
    for i, (ref, mask) in enumerate(zip(refs, masks)):
        files.extend([(f"ref-{i}-resized.png", ref, True),
                      (f"mask-{i}-resized.png", mask, False)])
    if not all((path / file).exists() for file, _, _ in files):
        return None
    return {file: difference(read_image(path / file, color), reference)
            for file, reference, color in files}


def read_result(path):
    if not (path / "latency.json").exists():
        return None
    mask = read_image(path / "mask.png", False) > 0
    pred = np.fromfile(path / "pred.f32", dtype="<f4").reshape(3, SIDE, SIDE)
    if not np.isfinite(pred).all():
        raise ValueError(f"{path} 的 raw pred 有非有限值")
    latency = json.loads((path / "latency.json").read_text())
    if not latency or any(len(values) != 10 for values in latency.values()):
        raise ValueError(f"{path} 的計時樣本數異常")
    return mask, pred, latency


def result_path(variant, case_id, rust_output):
    root = rust_output if rust_output is not None and variant.startswith("rust-") else OUTPUT
    return root / variant / case_id


def summarize_case(case, rust_output=None):
    name = case["id"]
    gt = read_image(DATA / case["gt"], False) > 0
    expected = resized(*load(case))
    base = read_result(OUTPUT / "torch-fp32" / name)
    result = {"n": len(case["refs"]), "variants": {}}
    for variant in VARIANTS:
        path = result_path(variant, name, rust_output)
        observed = read_result(path)
        if observed is None:
            continue
        mask, pred, latency = observed
        gt_mask = mask
        if gt_mask.shape != gt.shape:
            gt_mask = cv2.resize(mask.astype(np.uint8), gt.shape[::-1],
                                 interpolation=cv2.INTER_NEAREST) > 0
        row = {"iou_gt": iou(gt_mask, gt), "latency_ms": latency,
               "median_ms": {k: median(v) for k, v in latency.items()}}
        if base is not None:
            base_mask, base_pred, _ = base
            maximum, mean = prediction_error(pred, base_pred)
            rate = agreement(mask, base_mask)
            row.update(agreement=rate, agreement_pass=rate >= 0.999,
                       iou_fp32=iou(mask, base_mask), pred_max_abs=maximum,
                       pred_mean_abs=mean)
        if name == "hmbb":
            row["hmbb_pass"] = row["iou_gt"] > 0.9
        if variant.startswith("rust-"):
            differences = check_preproc(path, expected)
            row["preproc_diff_pixels"] = differences
            row["preproc_exact"] = differences is not None and not any(differences.values())
        result["variants"][variant] = row
    return result


def aggregate(results):
    groups = {}
    for n in (1, 2, 4, 8):
        for variant in VARIANTS:
            rows = [row["variants"][variant] for row in results.values()
                    if row["n"] == n and variant in row["variants"]]
            if not rows:
                continue
            numeric = [row for row in rows if "agreement" in row]
            group = {"count": len(rows), "mean_gt_iou": float(np.mean([row["iou_gt"] for row in rows])),
                     "median_ms": {key: median([value for row in rows
                                                for value in row["latency_ms"][key]])
                                   for key in rows[0]["latency_ms"]}}
            if numeric:
                group.update(min_agreement=min(row["agreement"] for row in numeric),
                             agreement_pass_count=sum(row["agreement_pass"] for row in numeric),
                             mean_iou_fp32=float(np.mean([row["iou_fp32"] for row in numeric])),
                             max_pred_abs=max(row["pred_max_abs"] for row in numeric),
                             mean_pred_abs=float(np.mean([row["pred_mean_abs"] for row in numeric])))
            if variant.startswith("rust-"):
                group["preproc_exact_count"] = sum(row["preproc_exact"] for row in rows)
            groups.setdefault(n, {})[variant] = group
    return groups


def markdown(results, groups, sweep, errors, rust_output, unverified_sweep=()):
    lines = ["# SegGPT Rust 推論 spike 實驗摘要", "",
             "各組延遲以該組所有案例的計時樣本取中位數，單位為 ms。"
             "每案例 warmup 3 次，計時 10 次。hmbb 的 GT IoU 沿用 repo 的尺寸對齊做法。",
             f"Rust 結果讀自 `{rust_output}`。",
             "", "## 延遲計時範圍", "",
             "| 實作 | 欄位 | 起訖 |",
             "|---|---|---|",
             "| PyTorch | `end_to_end_ms` | 從呼叫 `SegGPTBackend.infer()` 到回傳。"
             "包含重設狀態、target 前處理、prompt、GPU 同步及遙測。 |",
             "| PyTorch | `prompt_ms` | 初始 GPU 同步後，從呼叫 `service.prompt()` 前到結尾 GPU 同步後。"
             "包含 ref 與 mask 前處理、模型、資料傳輸及 mask 後處理。 |",
             "| ORT Python | `session_ms` | 從呼叫 `session.run()` 前到 CPU 取得結果。包含 H2D/D2H。 |",
             "| ORT Python | `end_to_end_ms` | 從 NumPy `inputs()` 前到 `postprocess()` 完成。"
             "包含 `session.run()`。 |",
             "| Rust ORT | `session_ms` | 從呼叫 Rust `session.run()` 前到回傳。 |",
             "| Rust ORT | `end_to_end_ms` | 從 Rust 建立前處理資料到 mask 後處理完成。"
             "包含張量包裝、推論與輸出擷取。 |",
             "",
             "各欄位均排除讀檔和寫檔。相同案例、相同硬體與負載下，可以直接比較同一實作的同一欄位。"
             "跨實作的端到端時間代表各自管線成本。PyTorch prompt 與 ORT session 的起訖也不同，"
             "不可直接當作模型速度差。",
             "", "## DAVIS 與 hmbb", "",
             "| N | 變體 | 案例 | 最低像素一致率 | 一致率達標 | 平均對 FP32 IoU | "
             "平均對 GT IoU | raw 最大絕對差 | raw 平均絕對差 | 前處理完全一致 | prompt | session | 端到端 |",
             "|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]

    def fmt(row, key):
        return f"{row[key]:.8g}" if key in row else "—"

    for n, variants in groups.items():
        for variant, row in variants.items():
            metrics = [fmt(row, key) for key in ("min_agreement", "agreement_pass_count",
                       "mean_iou_fp32", "mean_gt_iou", "max_pred_abs", "mean_pred_abs",
                       "preproc_exact_count")]
            lines.append(f"| {n} | {variant} | {row['count']} | " + " | ".join(metrics)
                         + f" | {fmt(row['median_ms'], 'prompt_ms')} | {fmt(row['median_ms'], 'session_ms')} | "
                         f"{fmt(row['median_ms'], 'end_to_end_ms')} |")

    lines += ["", "## hmbb 回歸", ""]
    for variant, row in results["hmbb"]["variants"].items():
        lines.append(f"- {variant} 的 GT IoU 為 {row['iou_gt']:.8f}，"
                     f"{'通過' if row['hmbb_pass'] else '未通過'} > 0.9 門檻。")

    lines += ["", "## Prompt 數量 sweep", "",
              "ORT N≥4 的 CUDA arena 按配置需求擴展，cuDNN 使用 HEURISTIC。"
              "N=8 配置 15 GiB arena 上限並關閉 cuDNN 最大 workspace。",
              ""]
    if unverified_sweep:
        lines += ["標為不可信的延遲缺少無其他推論負載的 GPU 量測。", ""]
    lines += ["| N | 變體 | prompt | session | 端到端 | raw 最大絕對差 |",
              "|---:|---|---:|---:|---:|---:|"]
    for n, variants in sweep.items():
        for variant, row in variants.items():
            median_ms = row["median_ms"]
            suffix = "（不可信）" if f"{variant}:{n}" in unverified_sweep else ""
            timings = [fmt(median_ms, key) + (suffix if key in median_ms else "")
                       for key in ("prompt_ms", "session_ms", "end_to_end_ms")]
            lines.append(f"| {n} | {variant} | " + " | ".join(timings)
                         + f" | {fmt(row, 'max_pred_abs')} |")
    lines += ["", "## 完整性", ""]
    for variant in VARIANTS:
        missing = [case for case, row in results.items() if variant not in row["variants"]]
        if missing:
            lines.append(f"- {variant} 缺少 {len(missing)} 個正式案例。")
        missing_sweep = [n for n in (1, 2, 4, 8) if variant not in sweep.get(n, {})]
        if missing_sweep:
            lines.append(f"- {variant} 缺少 sweep N={', '.join(map(str, missing_sweep))}。")
    for source, original in errors.items():
        lines += ["", f"### {source}", "", "```text", original.rstrip(), "```"]
    lines += ["", "逐案例指標與全部延遲樣本見 [summary.json](summary.json)。", "",
              "## ONNX 重現指令", "", "從 repo 根目錄執行。每個 sweep 使用獨立程序，"
              "量測前用 `docker ps` 確認無其他推論容器。", "",
              "```sh", 'spike() { just --justfile tools/spike/justfile "$@"; }',
              "spike onnx-testset",
              'just onnx-export-image',
              'just onnx-export "$SEGGPT_WORKSPACE/model" "$SEGGPT_WORKSPACE/output"',
              'just torch-golden "$SEGGPT_WORKSPACE/model" "$SEGGPT_WORKSPACE/data/testset" "$SEGGPT_WORKSPACE/output"',
              "spike onnx-compare" + "".join(f" --unverified-sweep {label}"
                                            for label in unverified_sweep), "```", ""]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--rust-output-root", type=Path, default=OUTPUT)
    parser.add_argument("--unverified-sweep", action="append", default=[],
                        choices=[f"{variant}:{n}" for variant in VARIANTS for n in (1, 2, 4, 8)])
    args = parser.parse_args()
    rust_output = args.rust_output_root
    results = {case["id"]: summarize_case(case, rust_output) for case in cases()}
    sweep_results = {case["id"]: summarize_case(case, rust_output) for case in cases(sweep=True)}
    groups = aggregate(results)
    sweep = aggregate(sweep_results)
    errors = {str(path.relative_to(OUTPUT)): path.read_text(errors="replace")
              for path in sorted(OUTPUT.glob("*/error*.log"))}
    if rust_output != OUTPUT:
        errors.update({str(path.relative_to(rust_output)): path.read_text(errors="replace")
                       for path in sorted(rust_output.glob("rust-*/error*.log"))})
    directory = OUTPUT / "compare"
    write_json(directory / "summary.json", {"cases": results, "groups": groups,
                                            "sweep_cases": sweep_results, "sweep": sweep,
                                            "errors": errors, "rust_output_root": str(rust_output),
                                            "unverified_sweep": args.unverified_sweep})
    (directory / "summary.md").write_text(markdown(results, groups, sweep, errors, rust_output, args.unverified_sweep))


if __name__ == "__main__":
    main()
