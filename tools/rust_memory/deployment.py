"""以 #44 的 statm 取樣重測選定的 Rust 設定。"""

import argparse
import json
from pathlib import Path

from baseline import CHECKOUT, check_gpu
from runtime import output, run


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=3)
    parser.add_argument("--cuda-image", default="seggpt-i54-runtime:local")
    parser.add_argument("--trt-image", default="seggpt-i54-runtime-prebuilt:local")
    parser.add_argument("--trt-model-dir", default="/ws/.cache/i54/runtime-context")
    args = parser.parse_args()
    if args.samples < 1:
        parser.error("--samples 必須大於零")

    workspace = Path(output(["bash", str(CHECKOUT / "tools/deploy_quant/workspace.sh")]))
    out = workspace / "output/i54/official-runtime"
    out.mkdir(parents=True, exist_ok=True)
    case = "bike-packing-n1"
    cases = json.loads((workspace / "data/testset/cases.json").read_text())
    inputs = next(item for item in cases if item["id"] == case)
    root = "/ws/data/testset"
    target = f"{root}/{inputs['target']}"
    refs = tuple(f"{root}/{ref[key]}" for ref in inputs["refs"] for key in ("image", "mask"))
    plans = {
        "rust-cuda": (args.cuda_image, "--measure", "/ws/output/i39/models"),
        "rust-tensorrt-prebuilt": (
            "-e", "NVIDIA_TF32_OVERRIDE=0", args.trt_image,
            "--measure", "--tensorrt-context", args.trt_model_dir,
        ),
    }
    images = {"rust-cuda": args.cuda_image, "rust-tensorrt-prebuilt": args.trt_image}
    metadata = {}
    for mode, image in images.items():
        detail = json.loads(output(["docker", "image", "inspect", image]))[0]
        metadata[mode] = {"tag": image, "id": detail["Id"], "bytes": detail["Size"]}
    (out / "images.json").write_text(json.dumps(metadata, indent=2) + "\n")
    results = []
    for sample in range(args.samples):
        for mode, command in plans.items():
            (out / f"{mode}-{sample}-preflight.txt").write_text(check_gpu() + "\n")
            print(f"{mode} {sample + 1}/{args.samples}", flush=True)
            mask = out / f"{mode}-{sample}.png"
            arguments = (*command, target, f"/ws/{mask.relative_to(workspace)}", *refs)
            result = run(out, workspace, mode, sample, arguments)
            results.append({"mode": mode, "sample": sample, **result})
            (out / "runtime.json").write_text(json.dumps(results, indent=2) + "\n")
    if any("error" in result for result in results):
        raise SystemExit("部分部署重量失敗，請讀 official-runtime/runtime.json")


if __name__ == "__main__":
    main()
