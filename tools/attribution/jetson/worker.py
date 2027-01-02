"""Jetson 的 Python＋ORT 量測程序。"""

import ctypes
import json
import os
from pathlib import Path
import sys
from time import perf_counter, time

from tools.attribution.jetson import protocol


CPU_ROOT = Path("/sys/devices/system/cpu")
EMC = Path("/sys/class/devfreq/bwmgr/cur_freq")


def n8_arena_bytes():
    """與 Rust（onnx::n8_arena_bytes）同一個變數與預設值。"""
    if "I35_N8_ARENA_BYTES" in os.environ:
        raise ValueError("I35_N8_ARENA_BYTES 已改名為 SEGGPT_N8_ARENA_BYTES，兩端共用")
    value = os.environ.get("SEGGPT_N8_ARENA_BYTES", str(15 * 1024**3))
    if not value.isdigit() or int(value) <= 0:
        raise ValueError(f"SEGGPT_N8_ARENA_BYTES 須為正整數：{value!r}")
    return int(value)


def read_int(path):
    try:
        return int(path.read_text().strip())
    except (OSError, ValueError):
        return None


def cpu_state(stat=Path("/proc/self/stat"), cpus=CPU_ROOT, emc=EMC):
    """目前執行的核心（/proc/self/stat 第 39 欄）、該核心 cpufreq 與 EMC 頻率；讀不到記為 None。"""
    core = int(stat.read_text().rsplit(")", 1)[1].split()[36])
    return {"cpu": core, "cpu_khz": read_int(cpus / f"cpu{core}/cpufreq/scaling_cur_freq"),
            "emc_hz": read_int(emc)}


def prewarm(ms):
    state = cpu_state()
    deadline = perf_counter() + ms / 1000
    while perf_counter() < deadline:
        pass
    return state


def controls():
    """單一變因的對照開關：cv2 執行緒數（只影響 Python）與 IOBinding（兩端）。"""
    threads = os.environ.get("I35_CV2_THREADS")
    if threads is not None and (not threads.isdigit() or int(threads) < 1):
        raise ValueError(f"I35_CV2_THREADS 須為正整數：{threads!r}")
    binding = os.environ.get("I35_IOBINDING", "0")
    if binding not in ("0", "1"):
        raise ValueError(f"I35_IOBINDING 須為 0 或 1：{binding!r}")
    # A2：Python 寫法消融。前處理變體取自 round2_ablation，後處理變體快取索引並就地運算。
    preprocess = os.environ.get("I35_PY_PREPROCESS", "baseline")
    if preprocess not in ("baseline", "preallocated", "blob"):
        raise ValueError(f"I35_PY_PREPROCESS 不支援：{preprocess!r}")
    postprocess = os.environ.get("I35_PY_POSTPROCESS", "baseline")
    if postprocess not in ("baseline", "cached"):
        raise ValueError(f"I35_PY_POSTPROCESS 不支援：{postprocess!r}")
    raw = os.environ.get("I35_CPU_PREWARM_MS", "0")
    if not raw.isascii() or not raw.isdecimal() or int(raw) > 0xffffffff:
        raise ValueError("I35_CPU_PREWARM_MS 須為非負的 32 位元整數")
    return {**({"cpu_prewarm_ms": int(raw)} if int(raw) else {}), "cv2_threads": int(threads) if threads else None, "iobinding": binding == "1",
            "preprocess": preprocess, "postprocess": postprocess}


def cached_postprocess(common):
    """與 common.postprocess 逐位元相同：同樣的運算順序，改為就地運算並快取最近鄰索引。"""
    import numpy as np

    std = common.STD[:, None, None]
    mean = common.MEAN[:, None, None]
    indices = {}
    buffer = {}

    def postprocess(pred, shape):
        source = pred[0]
        work = buffer.get(source.shape)
        if work is None:
            work = buffer[source.shape] = np.empty(source.shape, dtype=np.result_type(source, std))
        np.multiply(source, std, out=work)
        np.add(work, mean, out=work)
        np.multiply(work, 255, out=work)
        np.clip(work, 0, 255, out=work)
        rgb = work.astype(np.uint8)
        height, width = rgb.shape[1:]
        key = (shape[0], shape[1], height, width)
        if key not in indices:
            y, x = (np.minimum((np.arange(size, dtype=np.float32) *
                                (np.float32(src) / np.float32(size))).astype(np.intp), src - 1)
                    for size, src in zip(shape[:2], (height, width)))
            indices[key] = (y[:, None], x)
        y, x = indices[key]
        return rgb.sum(axis=0)[y, x] > 255

    return postprocess


def providers(ep, n):
    cuda = {"use_tf32": "0"}
    if n >= 4:
        cuda.update(arena_extend_strategy="kSameAsRequested", cudnn_conv_algo_search="HEURISTIC")
    if n == 8:
        cuda.update(cudnn_conv_use_max_workspace="0", gpu_mem_limit=str(n8_arena_bytes()))
    result = [("CUDAExecutionProvider", cuda)]
    if ep == "tensorrt":
        result.insert(0, ("TensorrtExecutionProvider", {"trt_fp16_enable": "False"}))
    return result


def inference_windows(times, prepared):
    # 前處理後讀取 CPU 狀態的空檔不在任何一個延遲分段內。
    return [[times[0], prepared], [times[1], times[3]]]


def measure_long(infer, emit):
    import gc

    events = []
    starts = {}

    def collect(phase, info):
        now = perf_counter()
        generation = info["generation"]
        if phase == "start":
            starts[generation] = now
        elif phase == "stop" and generation in starts:
            events.append({"generation": generation, "start_s": starts.pop(generation), "end_s": now})

    gc.callbacks.append(collect)
    try:
        for _ in range(protocol.LONG_SAMPLES):
            emit(infer())
    finally:
        gc.callbacks.remove(collect)
    return events


def measure(mode, infer, emit, *, begin=lambda: None):
    if mode != "cold":
        for _ in range(5):
            infer()
    begin()
    if mode == "long":
        return measure_long(infer, emit)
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


def smaps_wait(expected):
    if os.getenv("I46_SMAPS") == "1" and sys.stdin.readline().strip() != expected:
        raise ValueError(f"RSS 取樣器未送出 {expected}")


def main():
    ep, n, mode, model = sys.argv[1:]
    n = int(n)
    import hashlib
    import cv2
    import numpy
    import PIL
    import onnxruntime as ort
    from tools.onnx_export import common

    control = controls()
    if control["cv2_threads"]:
        cv2.setNumThreads(control["cv2_threads"])
    preprocess = common.inputs
    if control["preprocess"] != "baseline":
        from tools.attribution import round2_ablation
        preprocess = round2_ablation.optimized(common, control["preprocess"])
    postprocess = cached_postprocess(common) if control["postprocess"] == "cached" else common.postprocess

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
    parity = {}
    if control["preprocess"] != "baseline":
        from tools.attribution import round2_ablation
        parity["preprocess_mismatches"] = round2_ablation.mismatches(common.inputs(*images), preprocess(*images))
        if parity["preprocess_mismatches"]:
            raise RuntimeError(f"前處理變體與基線不同：{parity}")
    event("ready", parity=parity, pid=os.getpid(), ort_version=ort.__version__, ort_build_info=ort.get_build_info(),
          numpy=numpy.__version__, opencv=cv2.__version__, pillow=PIL.__version__,
          cv2_threads=cv2.getNumThreads(), affinity=sorted(os.sched_getaffinity(0)), controls=control)
    smaps_wait("RUN")
    last_mask = None

    binding = session.io_binding() if control["iobinding"] else None
    checked = {}

    ms = control.get("cpu_prewarm_ms", 0)

    def infer():
        initial = prewarm(ms) if ms else None
        before = cpu_state()
        times = [perf_counter()]
        inputs = preprocess(*images)
        if binding is not None:
            # IOBinding：輸入轉 OrtValue 算前處理，session 只含 ORT 執行，取輸出算後處理（與 Rust 相同邊界）。
            for name, array in inputs.items():
                binding.bind_ortvalue_input(name, ort.OrtValue.ortvalue_from_numpy(array))
            binding.bind_output("pred", "cpu")
        prepared = perf_counter()
        # 讀頻率放在兩個計時窗之間，不計入任何階段。
        after = cpu_state()
        times.append(perf_counter())
        if binding is None:
            prediction, = session.run(["pred"], inputs)
        else:
            session.run_with_iobinding(binding)
        times.append(perf_counter())
        if binding is not None:
            prediction = binding.copy_outputs_to_cpu()[0]
        nonlocal last_mask
        last_mask = postprocess(prediction, images[0].shape)
        times.append(perf_counter())
        if postprocess is not common.postprocess and "postprocess" not in checked:
            # 後處理變體在計時窗外逐位元核對一次。
            checked["postprocess"] = bool((last_mask == common.postprocess(prediction, images[0].shape)).all())
            if not checked["postprocess"]:
                raise RuntimeError("後處理變體與基線不同")
        row = {phase: (end - start) * 1000
               for phase, start, end in zip(protocol.PHASES, times, times[1:])}
        if mode == "long":
            row["inference_windows_s"] = inference_windows(times, prepared)
        row["preprocess_ms"] = (prepared - times[0]) * 1000
        if initial is not None:
            row.update(prewarm_cpu=initial["cpu"], prewarm_cpu_khz=initial["cpu_khz"])
        row.update({f"pre_{key}": value for key, value in before.items()})
        row.update({f"post_{key}": value for key, value in after.items()})
        return row

    gc_events = measure(mode, infer, lambda row: event("sample", **row), begin=lambda: event("begin"))
    extra = {"gc_events": gc_events} if mode == "long" else {}
    event("done", postprocess_parity=checked.get("postprocess"), **extra)
    smaps_wait("EXIT")
    event("mask", sha256=hashlib.sha256((last_mask.astype("uint8") * 255).tobytes()).hexdigest())
    if profile:
        session.end_profiling()
    if output := os.getenv("I35_MASK"):
        Path(output).write_bytes((last_mask.astype("uint8") * 255).tobytes())


if __name__ == "__main__":
    main()
