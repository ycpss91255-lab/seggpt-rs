"""第二輪依序執行。僅開放經驗收的階段，未就緒時保留續跑點。"""
import argparse
import fcntl
import json
import os
from pathlib import Path
import subprocess

from tools.attribution import desktop

STAGES = Path(__file__).resolve().parent / "stages"
ORDER = ("a1-m3", "a1-diagnostic", "a6", "a2", "m7", "m6", "m1", "m4")
READY = frozenset(("a1-m3", "a1-diagnostic"))
TRACK = desktop.ROOT / ".cache/i31-round2"


def preflight(root):
    worker = desktop.ROOT / ".cache/i31-final-supplement/timed-bin"
    if (worker.parent / "queue.exit").read_text().strip() != "0":
        raise ValueError("前置分段驗證未完成")
    subprocess.run(["sha256sum", "-c", "sha256.txt", "parity-sha256.txt"], cwd=worker, check=True)
    subprocess.run(["sha256sum", "-c", worker / "source-sha256.txt"],
                   cwd=root / "a1-source-587c6ec6", check=True)
    workspace = Path(subprocess.check_output(["bash", "tools/deploy_quant/workspace.sh"], text=True).strip())
    contexts = desktop.ROOT / ".cache/i31-desktop-run/contexts"
    if not os.access(worker / "seggpt_rs", os.X_OK) or not (workspace / "data/testset/cases.json").is_file():
        raise ValueError("缺少分段執行檔或案例")
    for n in desktop.COUNTS:
        model = f"seggpt_n{n}.onnx"
        for directory in (workspace / "output/onnx", contexts):
            if not (directory / model).stat().st_size:
                raise ValueError(f"{model} 為空")
        if not any(p.stat().st_size for p in (contexts / "engines").glob(f"seggpt_n{n}_*.engine")):
            raise ValueError(f"缺少 N={n} 預建 engine")


def check_ready(root):
    for key in ORDER:
        if key not in READY:
            break
        path = STAGES / f"{key}.sh"
        if not path.is_file() or not os.access(path, os.X_OK):
            return key
        subprocess.run(["bash", "-n", path], check=True)
    preflight(root)
    return None


def run_stage(key, root):
    # 續跑交由各 runner 驗證結果，不採信舊版的 stage.exit。
    subprocess.run([STAGES / f"{key}.sh"], check=True)
    if key == "a1-m3":
        summary = json.loads((root / "results/segments/summary.json").read_text())
        if {(row["ep"], row["n"]) for row in summary} != {
                (ep, n) for ep in desktop.EPS for n in desktop.COUNTS}:
            raise ValueError("分段矩陣不完整")
    elif key == "a1-diagnostic":
        from tools.attribution.round2_trt_diagnostic import plan
        for step in plan():
            files = (root / "results/trt-diagnostic").glob(f"{step.name}*/profile-summary.json")
            if not any(json.loads(p.read_text()).get("assignments") for p in files):
                raise ValueError("缺少 TensorRT 診斷節點證據")


def queue(root):
    state = root / "queue.state"
    status = root / "queue.exit"

    def finish(message, code):
        state.write_text(message + "\n")
        status.write_text(f"{code}\n")
        print(message, flush=True)
        return code

    with (root / "queue.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 75
        status.unlink(missing_ok=True)
        (root / "queue.pid").write_text(f"{os.getpid()}\n")
        key = "preflight"
        state.write_text("preflight\n")
        try:
            missing = check_ready(root)
            if missing:
                return finish(f"blocked {missing}", 75)
            for key in ORDER:
                marker = root / f"{key}.exit"
                marker.unlink(missing_ok=True)
                if key not in READY:
                    return finish(f"blocked {key}", 75)
                state.write_text(f"running {key}\n")
                run_stage(key, root)
                marker.write_text("0\n")
        except (OSError, ValueError, subprocess.CalledProcessError) as error:
            print(error, flush=True)
            if key == "preflight":
                return finish("blocked preflight", 75)
            marker.write_text("1\n")
            return finish(f"failed {key}", 1)
        return finish("complete", 0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true")
    args = parser.parse_args()
    if not args.run:
        missing = check_ready(TRACK)
        if missing:
            raise SystemExit(f"blocked {missing}")
        for key in ORDER:
            print(key, "ready" if key in READY else "blocked")
        return
    raise SystemExit(queue(TRACK))


if __name__ == "__main__":
    main()
