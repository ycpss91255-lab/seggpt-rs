"""驗證 CPU 推論、前處理及相同模型輸出的後處理。"""
import argparse
from pathlib import Path


def mask_scores(actual, expected):
    if len(actual) != len(expected) or not actual:
        raise ValueError("遮罩大小須相同且不可為空")
    agreement = 1 - byte_differences(actual, expected) / len(actual)
    intersection = sum(a & b for a, b in zip(actual, expected))
    union = sum(a | b for a, b in zip(actual, expected))
    return {"agreement": agreement, "iou": intersection / union if union else 1.0,
            "passed": agreement >= 0.999}


def byte_differences(actual, expected):
    return abs(len(actual) - len(expected)) + sum(a != b for a, b in zip(actual, expected))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python", type=Path, required=True)
    parser.add_argument("--rust", type=Path, required=True)
    parser.add_argument("--golden", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    import numpy as np
    from tools.onnx_export import common

    def compare_masks(actual, expected):
        if actual.shape != expected.shape:
            raise ValueError(f"遮罩形狀不同 {actual.shape}、{expected.shape}")
        return mask_scores((actual > 0).tobytes(), (expected > 0).tobytes())

    cases = common.cases()
    if len(cases) != 36 or len({case["id"] for case in cases}) != 36:
        parser.error("需要 36 個不重複的 golden 案例")

    results = []
    for case in cases:
        target, refs, masks = common.load(case)
        python, rust, golden = (directory / case["id"]
                                for directory in (args.python, args.rust, args.golden))
        resized_target, resized_refs, resized_masks = common.resized(target, refs, masks)
        inputs = {"target.rgb": resized_target}
        inputs.update({f"ref-{i}.rgb": image for i, image in enumerate(resized_refs)})
        inputs.update({f"mask-{i}.u8": mask for i, mask in enumerate(resized_masks)})
        differences = {name: byte_differences((rust / name).read_bytes(), value.tobytes())
                       for name, value in inputs.items()}
        actual = common.read_image(python / "mask.png", False)
        expected = common.read_image(golden / "mask.png", False)
        truth = common.read_image(common.DATA / case["gt"], False)
        rust_mask = common.read_image(rust / "mask.png", False)
        rust_pred = np.fromfile(rust / "pred.f32", dtype="<f4").reshape(1, 3, 448, 448)
        postprocessed = common.postprocess(rust_pred, target.shape)
        pred = np.fromfile(python / "pred.f32", dtype="<f4")
        golden_pred = np.fromfile(golden / "pred.f32", dtype="<f4")
        error = np.abs(pred - golden_pred)
        results.append({
            "case": case["id"], "n": len(refs), "golden": compare_masks(actual, expected),
            "gt_iou": compare_masks(actual, truth)["iou"],
            "golden_gt_iou": compare_masks(expected, truth)["iou"],
            "raw_max_abs_error": float(error.max()), "raw_mean_abs_error": float(error.mean()),
            "preproc_byte_differences": differences,
            "postproc_pixel_differences": byte_differences(
                postprocessed.tobytes(), (rust_mask > 0).tobytes()),
        })

    summary = {
        "cases": results,
        "accuracy_passed": sum(row["golden"]["passed"] for row in results),
        "preproc_exact": sum(not any(row["preproc_byte_differences"].values()) for row in results),
        "postproc_exact": sum(not row["postproc_pixel_differences"] for row in results),
    }
    common.write_json(args.output, summary)
    return 0 if all(summary[key] == 36 for key in ("accuracy_passed", "preproc_exact",
                                                   "postproc_exact")) else 1


if __name__ == "__main__":
    raise SystemExit(main())
