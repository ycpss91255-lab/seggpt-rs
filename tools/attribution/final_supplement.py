"""串行驗證前後處理耗時及最小引擎功耗矩陣。"""
import argparse
import json
from pathlib import Path

from tools.attribution import desktop, desktop_report, supplement_driver


def segmented_plan():
    return [
        (repeat, desktop.Run(language, "cuda", n, 0))
        for repeat in (1, 2, 3)
        for index, n in enumerate(desktop.COUNTS)
        for language in (("python", "rust") if (repeat + index) % 2 else ("rust", "python"))
    ]


def telemetry_plan():
    settings = tuple(dict.fromkeys(
        setting for pair in supplement_driver.COMPARISONS.values() for setting in pair
    ))
    return [
        supplement_driver.Run("telemetry", configuration, allocator, n, 0)
        for index in range(len(settings))
        for n, (configuration, allocator) in (
            (1, settings[index]), (2, settings[(index + 2) % len(settings)]),
        )
    ]


def compare_segment(baseline, result):
    old = baseline["statistics"]
    new = result["statistics"]
    old_end = old["end_to_end_ms"]["p50_ms"]
    new_end = new["end_to_end_ms"]["p50_ms"]
    delta = new_end - old_end
    return {
        "formal_p50_ms": old_end,
        "segmented_p50_ms": new_end,
        "relative_delta_percent": 100 * delta / old_end,
        "session_delta_ms": new["session_ms"]["p50_ms"] - old["session_ms"]["p50_ms"],
        "over_five_percent": abs(delta) > old_end * 0.05,
    }


def run(args):
    with desktop.desktop_lock():
        differences = []
        for repeat, step in segmented_plan():
            directory = args.output / "segments" / f"r{repeat}" / step.name
            directory.parent.mkdir(parents=True, exist_ok=True)
            command = desktop.command(
                step, args.workspace / "data", args.workspace / "output/onnx", args.contexts,
                directory, nice=True, timed=True, rust_binary=args.rust_binary,
            )
            print(f"分段第 {repeat} 輪 {step.name}", flush=True)
            desktop.run_measurement(step, command, directory, resume=True, require_window=True)
            result = json.loads((directory / "result.json").read_text())
            for key in ("preprocess_ms", "session_ms", "postprocess_ms", "end_to_end_ms"):
                if len(result["statistics"][key]["samples_ms"]) != 100:
                    raise RuntimeError(f"{step.name} 的 {key} 缺少 100 筆樣本")
            baseline = json.loads((args.baseline / step.name / "result.json").read_text())
            differences.append({"round": repeat, "run": step.name, **compare_segment(baseline, result)})
        desktop.write_json(args.output / "segment-baseline-differences.json", differences)

        for index, step in enumerate(telemetry_plan()):
            directory = args.output / "telemetry" / step.name
            directory.parent.mkdir(parents=True, exist_ok=True)
            command = supplement_driver.command(
                step, args.workspace, args.contexts, args.supplement_root, directory,
            )
            print(f"暖機遙測 {index + 1}/14 {step.name}", flush=True)
            desktop.run_measurement(step, command, directory, resume=True, require_window=True)
            result = json.loads((directory / "result.json").read_text())
            if "gpu_before_inference_run" not in result:
                raise RuntimeError(f"{step.name} 缺少起跑前 GPU 溫度")
            metrics = desktop_report.infer_gpu(directory)
            if metrics["status"]:
                print(f"{step.name}：{metrics['status']}", flush=True)
                if index == 0:
                    raise RuntimeError("首組暖機遙測的推論窗驗收未通過")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("workspace", "contexts", "supplement-root", "output", "rust-binary", "baseline"):
        parser.add_argument(f"--{name}", type=lambda path: Path(path).resolve(), required=True)
    parser.add_argument("--run", action="store_true")
    args = parser.parse_args()
    if args.run:
        if not args.rust_binary.is_file():
            parser.error("找不到已驗證的 Rust CLI")
        run(args)
    else:
        for repeat, step in segmented_plan():
            print(f"分段 {repeat} {step.name}")
        for step in telemetry_plan():
            print(f"遙測 {step.name}")


if __name__ == "__main__":
    main()
