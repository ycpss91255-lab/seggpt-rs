"""在相同容器掛載與案例下量測各執行模式。"""
import argparse
import json
import subprocess
from contextlib import redirect_stderr
from pathlib import Path
from tempfile import TemporaryDirectory

from measure import measure


def output(command):
    return subprocess.check_output(command, text=True, timeout=10).strip()


def check_gpu_containers():
    running = output(["docker", "ps", "--format", "{{.Image}}"])
    competing = [
        image for image in running.splitlines()
        if image.rsplit("/", 1)[-1].startswith(("seggpt-i48-", "seggpt-rust-spike"))
    ]
    if competing:
        raise SystemExit(f"已有量測容器執行中 {'、'.join(competing)}")
    return running


def gpu_memory():
    try:
        result = output([
            "nvidia-smi", "--id=0", "--query-gpu=memory.used",
            "--format=csv,noheader,nounits",
        ])
        return int(result)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def run(out, workspace, label, count, arguments, *, snapshot_rss=None):
    with TemporaryDirectory(prefix="sample-", dir=out) as folder:
        cidfile = Path(folder) / "cid"
        command = [
            "docker", "run", "--rm", "-i", "--cidfile", str(cidfile),
            "--network", "none", "--device", "/dev/dxg",
            "-v", "/usr/lib/wsl:/usr/lib/wsl:ro", "-v", f"{workspace}:/ws",
            "-e", "PYTHONDONTWRITEBYTECODE=1", "-e", "SEGGPT_PRECISION=fp32",
            "-e", "TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD=1", "-e", "CUDA_VISIBLE_DEVICES=0",
            *arguments,
        ]
        def resolve_pid():
            return int(output(["docker", "inspect", "-f", "{{.State.Pid}}", cidfile.read_text().strip()]))

        log = out / f"{label}-{count}.log"
        baseline = gpu_memory()
        with log.open("w") as stream, redirect_stderr(stream):
            stream.write(json.dumps(command) + "\n")
            stream.flush()
            try:
                result = measure(
                    command, 1800, resolve_pid=resolve_pid, sample_gpu=gpu_memory,
                    stderr=stream, snapshot_rss=snapshot_rss,
                )
            except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
                result = {"error": str(exc)}
            finally:
                if cidfile.exists():
                    subprocess.run(
                        ["docker", "stop", "--time", "1", cidfile.read_text().strip()],
                        capture_output=True, timeout=15, check=False,
                    )
        return {"gpu_baseline_mib": baseline, **result}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--samples", type=int, default=3)
    parser.add_argument("--case", default="bike-packing-n1")
    parser.add_argument("--modes", nargs="+", choices=["cuda", "tensorrt"],
                        default=["cuda", "tensorrt"])
    args = parser.parse_args()
    if args.samples < 1:
        parser.error("samples 必須大於零")
    workspace = Path(output(["bash", str(Path(__file__).with_name("workspace.sh"))]))
    out = workspace / "output/i44"
    out.mkdir(parents=True, exist_ok=True)
    (out / "docker-preflight.txt").write_text(check_gpu_containers() + "\n")
    with (out / "gpu-preflight.txt").open("w") as stream:
        subprocess.run(["nvidia-smi"], stdout=stream, stderr=subprocess.STDOUT, check=True)
    processes = output([
        "nvidia-smi", "--query-compute-apps=pid", "--format=csv,noheader,nounits",
    ])
    if processes.strip() not in ("", "[N/A]"):
        raise SystemExit(f"GPU 上有運算程序：{processes}")
    results = []
    with TemporaryDirectory(prefix="trt-", dir=out) as cache_root:
        for i in range(args.samples):
            cache = Path(cache_root) / str(i)
            cache_in_container = f"/ws/{cache.relative_to(workspace)}"
            plans = {
                "cuda": ("seggpt-i44-rust:local", "cuda", args.case, cache_in_container),
                "tensorrt": ("seggpt-i44-rust:local", "tensorrt", args.case, cache_in_container),
            }
            for mode in args.modes:
                label = "tensorrt-empty" if mode == "tensorrt" else mode
                check_gpu_containers()
                result = run(out, workspace, label, i, plans[mode])
                results.append({"mode": label, "sample": i, **result})
                if mode == "tensorrt" and "error" not in result:
                    if any(cache.rglob("*.engine")):
                        check_gpu_containers()
                        result = run(out, workspace, "tensorrt-cached", i, plans[mode])
                    else:
                        result = {"error": "空 cache 執行未產生 .engine"}
                    results.append({"mode": "tensorrt-cached", "sample": i, **result})
                (out / "runtime.json").write_text(json.dumps(results, indent=2) + "\n")
    if any("error" in result for result in results):
        raise SystemExit("部分量測失敗，請讀 runtime.json 與各模式日誌")


if __name__ == "__main__":
    main()
