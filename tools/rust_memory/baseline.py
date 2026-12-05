"""沿用 #44 的標記與容器量測流程，補取各模式的 smaps。"""

import argparse
import json
from pathlib import Path
from tempfile import mkdtemp

from runtime import check_gpu_containers, output, run
from smaps import read_snapshot


CHECKOUT = Path(__file__).resolve().parents[2]
DEFAULT_CASE = "bike-packing-n1"


def check_gpu():
    check_gpu_containers()
    status = output(["nvidia-smi"])
    processes = output([
        "nvidia-smi", "--query-compute-apps=pid", "--format=csv,noheader,nounits",
    ])
    if processes not in ("", "[N/A]"):
        raise SystemExit(f"GPU 上有運算程序 {processes}")
    return status


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=3)
    parser.add_argument("--case", default=DEFAULT_CASE)
    parser.add_argument("--resume", action="store_true", help="保留已完成的輪次")
    args = parser.parse_args()
    if args.samples < 1:
        parser.error("--samples 必須大於零")

    workspace = Path(output(["bash", str(CHECKOUT / "tools/deploy_quant/workspace.sh")]))
    out = workspace / "output/i54"
    out.mkdir(parents=True, exist_ok=True)
    result_path = out / "baseline.json"
    results = json.loads(result_path.read_text()) if args.resume and result_path.is_file() else []
    # 第一批量測由預設案例產生，早期產物尚未保存案例欄位。
    if any(entry.get("case", DEFAULT_CASE) != args.case for entry in results):
        raise SystemExit("案例與既有量測不同")
    (out / "gpu-preflight.txt").write_text(check_gpu() + "\n")
    # 每個樣本從獨立的空 cache 開始，保留 engine 以便重測。
    cache_root = workspace / ".cache/i54"
    cache_root.mkdir(parents=True, exist_ok=True)
    cache_run = Path(mkdtemp(prefix="baseline-", dir=cache_root))
    (out / "engine-cache.txt").write_text(str(cache_run) + "\n")
    modes = {"cuda", "tensorrt-empty", "tensorrt-cached"}
    completed = {
        sample for sample in range(args.samples)
        if {entry["mode"] for entry in results
            if entry["sample"] == sample and "error" not in entry} >= modes
    }
    for sample in range(args.samples):
        if sample in completed:
            continue
        results = [entry for entry in results if entry["sample"] != sample]
        cache = cache_run / str(sample)
        container_cache = f"/ws/{cache.relative_to(workspace)}"
        rust = "seggpt-i44-rust:local"
        trt = ("-e", "SEGGPT_TRT10_LIB_DIR=/ws/.cache/trt10",
               rust, "tensorrt", args.case, container_cache)
        plans = [
            ("cuda", (rust, "cuda", args.case, container_cache)),
            ("tensorrt-empty", trt),
            ("tensorrt-cached", trt),
        ]
        for mode, command in plans:
            (out / f"{mode}-{sample}-preflight.txt").write_text(check_gpu() + "\n")
            print(f"{mode} {sample + 1}/{args.samples}", flush=True)
            if mode == "tensorrt-cached" and not any(cache.rglob("*.engine")):
                result = {"error": "空 cache 執行未產生 .engine"}
            else:
                result = run(out, workspace, mode, sample, command, snapshot_rss=read_snapshot)
            results.append({"mode": mode, "sample": sample, "case": args.case, **result})
            result_path.write_text(json.dumps(results, indent=2) + "\n")
    if any("error" in result for result in results if result["mode"] in modes):
        raise SystemExit("部分基線量測失敗，請讀 baseline.json 與各模式日誌")


if __name__ == "__main__":
    main()
