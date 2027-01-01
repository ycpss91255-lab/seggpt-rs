"""實際載入的函式庫、ORT 生效設定與節點指派證據。"""

from collections import Counter, defaultdict
import hashlib
from pathlib import Path
import re
import struct


LIBRARY = re.compile(r"(?:lib(?:onnxruntime|nvinfer|nvonnxparser|cuda|cublas|cudnn|cufft|nvrtc|nvJitLink)"
                     r"[\w.-]*|onnxruntime_pybind11_state[\w.-]*)\.so(?:\.[\w.-]+)?")
OPTIONS = {
    "execution_mode": r"execution_mode",
    "enable_cpu_mem_arena": r"enable_cpu_mem_arena",
    "graph_optimization_level": r"graph_optimization_level",
    "intra_op_threads": r"intra_op_param[^}]*?thread_pool_size",
    "inter_op_threads": r"inter_op_param[^}]*?thread_pool_size",
}


def mapped(maps):
    paths = {fields[5] for line in maps.splitlines()
             if len(fields := line.split(maxsplit=5)) == 6 and LIBRARY.fullmatch(Path(fields[5]).name)}
    return sorted(paths)


def build_id(path):
    """由 ELF 的 GNU note 取出 build-id，沒有時回傳 None。"""
    header = struct.pack("<III", 4, 20, 3) + b"GNU\0"
    with open(path, "rb") as library:
        _, found, rest = library.read(1 << 20).partition(header)
    return rest[:20].hex() if found else None


def shared_objects(maps):
    """程序映射的所有共用函式庫，供檢查檔案快取。"""
    paths = {fields[5] for line in maps.splitlines() if len(fields := line.split(maxsplit=5)) == 6}
    return sorted(path for path in paths if re.search(r"\.so(\.[\w.-]+)?$", path))


def libraries(pid):
    result = {}
    for name in mapped(Path(f"/proc/{pid}/maps").read_text()):
        with open(name, "rb") as library:
            result[Path(name).name] = hashlib.file_digest(library, "sha256").hexdigest()
    return result


def profile(events):
    nodes, kernel, session = Counter(), Counter(), defaultdict(list)
    for event in events:
        provider = (event.get("args") or {}).get("provider")
        if event.get("cat") == "Node" and provider and event["name"].endswith("_kernel_time"):
            nodes[provider] += 1
            kernel[provider] += event["dur"]
        elif event.get("cat") == "Session" and "dur" in event:
            session[event["name"]].append(event["dur"])
    if not nodes:
        raise ValueError("profile 沒有節點的執行提供者證據")
    return {"nodes": dict(nodes), "kernel_us": dict(kernel), "session_us": dict(session)}


def session_options(log):
    return {name: int(match[1]) if (match := re.search(pattern + r"\s*:\s*(\d+)", log)) else None
            for name, pattern in OPTIONS.items()}


def option_differences(python, rust):
    """列出兩端生效值不同或只有一端回報的執行提供者選項。"""
    report = {}
    for provider in sorted({**python, **rust}):
        ours, theirs = python.get(provider, {}), rust.get(provider, {})
        rows = {key: [ours.get(key), theirs.get(key)] for key in sorted({**ours, **theirs})
                if ours.get(key) != theirs.get(key)}
        if rows:
            report[provider] = rows
    return report
