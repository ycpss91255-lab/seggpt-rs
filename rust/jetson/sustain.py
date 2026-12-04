"""執行固定案例的連續負載，保留同一 session。"""

import argparse
import json
import os
from pathlib import Path
import resource
import subprocess
from time import monotonic, sleep, time


def repeated_cases(case, data, count):
    refs = [{key: str(data / path) for key, path in ref.items()} for ref in case["refs"]]
    return [
        {**case, "id": f"repeat-{index:06}", "target": str(data / case["target"]), "refs": refs}
        for index in range(count)
    ]


def completed(root):
    blocks = []
    for path in sorted(root.glob("**/latency.json")):
        try:
            samples = json.loads(path.read_text())["end_to_end_ms"]
        except json.JSONDecodeError:
            # 停止工作時可能正在寫最後一案，僅使用完整樣本。
            continue
        blocks.append({"end": path.stat().st_mtime, "end_to_end_ms": samples})
    return blocks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    seconds, *command = args.command
    duration = float(seconds)
    if duration <= 0:
        parser.error("持續時間必須大於零")
    data = Path("/ws/data/testset")
    entries = json.loads((data / "cases.json").read_text())
    case = next(case for case in entries if case["id"] == "bike-packing-n1")
    root = args.directory.resolve()
    fixtures = root / "fixtures"
    fixtures.mkdir(parents=True, exist_ok=True)
    (fixtures / "cases.json").write_text(json.dumps(repeated_cases(case, data, 6000)))
    output = root / "cases"
    env = {**os.environ, "SEGGPT_TESTSET": str(fixtures)}
    command += ["--n", "1", "--output", str(output)]

    idle_start = time()
    sleep(20)
    idle_end = time()
    with subprocess.Popen(command, env=env) as child:
        try:
            deadline = monotonic() + 180
            while not completed(output):
                if child.poll() is not None:
                    raise RuntimeError(f"持續負載在取得第一組樣本前結束：{child.returncode}")
                if monotonic() >= deadline:
                    raise TimeoutError("持續負載等待第一組樣本逾時")
                sleep(0.5)
            active_start = time()
            try:
                status = child.wait(timeout=duration)
                raise RuntimeError(f"持續負載提前結束：{status}")
            except subprocess.TimeoutExpired:
                active_end = time()
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()

    blocks = completed(output)
    report = {
        "started_at": active_start,
        "finished_at": active_end,
        "duration_seconds": active_end - active_start,
        "blocks": blocks,
        "end_to_end_ms": [sample for block in blocks for sample in block["end_to_end_ms"]],
        "process_peak_rss_kib": resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss,
    }
    (root / "sustained.json").write_text(json.dumps(report, indent=2) + "\n")
    (root / "phases.json").write_text(json.dumps({"idle": [idle_start, idle_end]}) + "\n")


if __name__ == "__main__":
    main()
