"""Jetson 的 Python＋ORT 量測程序。"""

import ctypes
import json
import os
from pathlib import Path
import sys
from time import perf_counter, time

from tools.attribution.jetson import protocol


def providers(ep, n):
    cuda = {"use_tf32": "0"}
    if n >= 4:
        cuda.update(arena_extend_strategy="kSameAsRequested", cudnn_conv_algo_search="HEURISTIC")
    if n == 8:
        limit = int(os.getenv("I35_N8_ARENA_BYTES", str(15 * 1024**3)))
        if limit <= 0:
            raise ValueError("N=8 CUDA arena 上限必須大於零")
        cuda.update(cudnn_conv_use_max_workspace="0", gpu_mem_limit=str(limit))
    result = [("CUDAExecutionProvider", cuda)]
    if ep == "tensorrt":
        result.insert(0, ("TensorrtExecutionProvider", {"trt_fp16_enable": "False"}))
    return result


def measure(mode, infer, emit, *, begin=lambda: None):
    if mode != "cold":
        for _ in range(5):
            infer()
    begin()
    deadline = perf_counter() + 600
    count = 0
    while count < {"warm": 100, "cold": 1, "sustain": 0}[mode] or (
        mode == "sustain" and perf_counter() < deadline
    ):
        emit(infer())
        count += 1


def event(name, **fields):
    if name in ("ready", "done"):
        for line in Path("/proc/self/status").read_text().splitlines():
            key, _, value = line.partition(":")
            if key in ("VmRSS", "VmHWM"):
                fields[key] = int(value.split()[0])
    print("I35 " + json.dumps({"event": name, "time": time(), **fields}), flush=True)


def main():
    ep, n, mode, model = sys.argv[1:]
    n = int(n)
    import hashlib
    import onnxruntime as ort
    from tools.onnx_export import common

    case = common.cases()[0]
    images = common.load({**case, "refs": [case["refs"][0]] * n})
    options = ort.SessionOptions()
    options.add_session_config_entry("session.disable_cpu_ep_fallback", "1")
    if profile := os.getenv("I35_PROFILE"):
        options.enable_profiling = True
        options.profile_file_prefix = profile
    selected = providers(ep, n)
    session = ort.InferenceSession(model, sess_options=options, providers=selected)
    if session.get_providers()[0] != selected[0][0]:
        raise RuntimeError(f"預期 {selected[0][0]}，實際為 {session.get_providers()}")
    session.disable_fallback()
    trim = ctypes.CDLL(None).malloc_trim
    trim.argtypes = (ctypes.c_size_t,)
    trim(0)
    event("ready", pid=os.getpid(), ort_version=ort.__version__)
    last_mask = None

    def infer():
        times = [perf_counter()]
        inputs = common.inputs(*images)
        times.append(perf_counter())
        prediction, = session.run(["pred"], inputs)
        times.append(perf_counter())
        nonlocal last_mask
        last_mask = common.postprocess(prediction, images[0].shape)
        times.append(perf_counter())
        return {phase: (end - start) * 1000
                for phase, start, end in zip(protocol.PHASES, times, times[1:])}

    measure(mode, infer, lambda row: event("sample", **row), begin=lambda: event("begin"))
    event("done")
    event("mask", sha256=hashlib.sha256((last_mask.astype("uint8") * 255).tobytes()).hexdigest())
    if profile:
        session.end_profiling()
    if output := os.getenv("I35_MASK"):
        Path(output).write_bytes((last_mask.astype("uint8") * 255).tobytes())


if __name__ == "__main__":
    main()
