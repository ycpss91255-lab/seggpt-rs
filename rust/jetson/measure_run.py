"""量測 Orin 啟動時間、程序 RSS 及系統可用記憶體。"""

import argparse
import json
import os
from pathlib import Path


def system_memory_mib(contents):
    values = {}
    for line in contents.splitlines():
        label, _, value = line.partition(":")
        if label in {"MemTotal", "MemAvailable"}:
            values[label] = int(value.split()[0]) // 1024
    return values["MemTotal"], values["MemAvailable"]


def memory():
    return system_memory_mib(Path("/proc/meminfo").read_text())


def system_used_mib():
    total, available = memory()
    return total - available


def high_water(pid):
    status = Path(f"/proc/{pid}/status").read_text().splitlines()
    kib = int(next(line.split()[1] for line in status if line.startswith("VmHWM:")))
    return {"vm_hwm_kib": kib}


def run_measurement(command):
    from measure import measure

    total, available = memory()
    result = measure(command, timeout=1800, sample_gpu=system_used_mib, snapshot_rss=high_water)
    first = result["first_inference_seconds"]
    inference = result["inference_seconds"]
    print(json.dumps({
        "first_inference_seconds": first,
        "first_inference_after_load_seconds": inference,
        "startup_and_session_seconds": first - inference,
        "idle_rss_bytes": result["idle_rss_bytes"],
        "load_peak_rss_kib": result["idle_smaps"]["vm_hwm_kib"],
        "process_peak_rss_kib": result["inference_peak_smaps"]["vm_hwm_kib"],
        "system_total_mib": total,
        "system_available_before_mib": available,
        "system_available_idle_mib": total - result["idle_gpu_mib"],
        "system_available_min_during_inference_mib": total - result["inference_peak_gpu_mib"],
    }, indent=2))



def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("worker")
    parser.add_argument("ep", choices=("cuda", "tensorrt", "tensorrt-only"))
    parser.add_argument("case")
    parser.add_argument("model_dir")
    parser.add_argument("engine_cache")
    args = parser.parse_args()

    os.environ["NVIDIA_TF32_OVERRIDE"] = "0"
    run_measurement([args.worker, args.ep, args.case, args.model_dir, args.engine_cache])


if __name__ == "__main__":
    main()
