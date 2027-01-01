"""Jetson 的 Python＋ORT 量測程序。"""

from time import time

INTERPRETER = time()

import ctypes
import json
import os
from pathlib import Path
import sys
from time import perf_counter

LAZY = bool(os.getenv("I48_LAZY"))
if LAZY:
    PHASES = ("preprocess_ms", "session_ms", "postprocess_ms")
else:
    import gc
    import resource
    from tools.attribution.jetson.protocol import PHASES


def providers(ep, n):
    if ep == "cpu":
        return [("CPUExecutionProvider", {})]
    cuda = {"use_tf32": "1" if ep == "cuda-tf32" else "0"}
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


def session_settings(ep, environ):
    """回傳是否禁止退回 CPU EP，以及明確指定的 intra-op 執行緒數。"""
    threads = environ.get("I48_THREADS")
    if threads is not None and int(threads) < 1:
        raise ValueError("I48_THREADS 必須為正整數")
    return ep != "cpu", int(threads) if threads else None


def phases(times, faults=None):
    row = {phase: (end - start) * 1000
           for phase, start, end in zip(PHASES, times, times[1:])}
    if faults:
        row["minor_faults"] = [end - start for start, end in zip(faults, faults[1:])]
    return row


def measure(mode, infer, emit, *, begin=lambda: None):
    if mode != "cold":
        for _ in range(5):
            infer()
    begin()
    deadline = perf_counter() + 600
    count = 0
    while count < {"long": 1000, "warm": 100, "diagnostic": 30, "cold": 1, "sustain": 0}[mode] or (
        mode == "sustain" and perf_counter() < deadline
    ):
        emit(infer())
        count += 1


def memory(status):
    """取出程序狀態中的駐留記憶體，並區分匿名頁與檔案頁。"""
    rows = (line.partition(":") for line in status.splitlines())
    return {key: int(value.split()[0]) for key, _, value in rows
            if key in ("VmHWM", "VmRSS", "RssAnon", "RssFile")}


def step(state, prepare, run, finish, mark):
    """執行一次推論，回傳四個時間點。前次輸出在計時前釋放，與 Rust 的邊界相同。"""
    state.clear()
    times = [mark()]
    inputs = prepare()
    times.append(mark())
    state["prediction"] = run(inputs)
    times.append(mark())
    state["mask"] = finish(state["prediction"])
    times.append(mark())
    return times


def convert(run, record, clock=perf_counter):
    """改用 OrtValue 執行，單獨記錄輸出轉成 NumPy 的毫秒數。"""
    def execute(inputs):
        value, = run(inputs)
        start = clock()
        array = value.numpy()
        record((clock() - start) * 1000)
        return array

    return execute


class Collections:
    """記錄每次垃圾回收的世代與毫秒數，附在當次推論的紀錄。"""

    def __init__(self, clock=perf_counter):
        self.clock = clock
        self.started = None
        self.rows = []

    def __call__(self, phase, info):
        if phase == "start":
            self.started = self.clock()
        else:
            self.rows.append([info["generation"], (self.clock() - self.started) * 1000])

    def take(self):
        rows, self.rows = self.rows, []
        return rows


def event(name, /, **fields):
    if name in ("stage", "ready", "done"):
        fields.update(memory(Path("/proc/self/status").read_text()))
    print("I35 " + json.dumps({"event": name, "time": time(), **fields}), flush=True)


def open_session(ort, ep, n, model):
    options = ort.SessionOptions()
    gpu_only, threads = session_settings(ep, os.environ)
    if gpu_only:
        options.add_session_config_entry("session.disable_cpu_ep_fallback", "1")
    if threads:
        options.intra_op_num_threads = threads
    if os.getenv("I48_AUDIT"):
        options.log_severity_level = 1
    profile = os.getenv("I35_PROFILE")
    if profile:
        options.enable_profiling = True
        options.profile_file_prefix = profile
    selected = providers(ep, n)
    session = ort.InferenceSession(model, sess_options=options, providers=selected)
    if session.get_providers()[0] != selected[0][0]:
        raise RuntimeError(f"預期 {selected[0][0]}，實際為 {session.get_providers()}")
    session.disable_fallback()
    audit = {"ort_version": ort.__version__}
    if os.getenv("I48_AUDIT"):
        audit.update(provider_options=session.get_provider_options(), build_info=ort.get_build_info())
    return (session, lambda inputs: session.run(["pred"], inputs)[0], audit,
            session.end_profiling if profile else lambda: None)


def open_shared_core(ep, n, model):
    """改用 Rust 載入的 libonnxruntime.so，其餘條件不變。"""
    from tools.attribution.dgx import capi

    session = capi.Session(model, providers(ep, n))
    return session, session.run, session.audit, session.finish


def cv_settings(cv, environ):
    if not hasattr(cv, "getNumThreads"):
        return {}
    requested = environ.get("I48_CV_THREADS")
    if requested is not None:
        cv.setNumThreads(int(requested))
    actual = cv.getNumThreads()
    if requested is not None and actual != int(requested):
        raise RuntimeError(f"OpenCV 執行緒數預期為 {requested}，實際為 {actual}")
    return {"cv_threads": actual}


def main(prepare=lambda common: None, interpreter=INTERPRETER):
    ep, n, mode, model = sys.argv[1:]
    n = int(n)

    def stage(name):
        event("stage", name=name)

    # 依序記錄各載入步驟的完成時間與記憶體，供冷啟動與 RSS 拆解。
    event("stage", name="interpreter", time=interpreter)
    if not LAZY:
        import hashlib
    stage("harness")
    import numpy  # noqa: F401
    stage("numpy")
    if not os.getenv("I48_CORE"):
        import onnxruntime as ort
    stage("onnxruntime")
    import cv2
    cv_info = cv_settings(cv2, os.environ)
    stage("cv2")
    from tools.onnx_export import common

    prepare(common)
    case = common.cases()[0]
    images = common.load({**case, "refs": [case["refs"][0]] * n})
    stage("decode")
    if os.getenv("I48_CORE"):
        session, run, audit, finish = open_shared_core(ep, n, model)
    else:
        session, run, audit, finish = open_session(ort, ep, n, model)
    stage("session")
    trim = ctypes.CDLL(None).malloc_trim
    trim.argtypes = (ctypes.c_size_t,)
    trim(0)
    event("ready", pid=os.getpid(), **cv_info, **audit)
    state = {}
    collections = Collections()
    if mode == "long":
        import gc
        gc.callbacks.append(collections)
    count_faults = bool(os.getenv("I48_FAULTS"))
    if count_faults:
        import resource

    conversions = []
    if os.getenv("I48_ORTVALUE"):
        run = convert(lambda inputs: session.run_with_ort_values(
            ["pred"], {key: ort.OrtValue.ortvalue_from_numpy(value) for key, value in inputs.items()}),
            conversions.append)

    def infer():
        faults = []

        def mark():
            if count_faults:
                faults.append(resource.getrusage(resource.RUSAGE_SELF).ru_minflt)
            return perf_counter()

        row = phases(step(state, lambda: common.inputs(*images), run,
                          lambda prediction: common.postprocess(prediction, images[0].shape), mark), faults)
        if mode == "long":
            row["gc"] = collections.take()
        if conversions:
            row["convert_ms"] = conversions.pop()
        return row

    measure(mode, infer, lambda row: event("sample", **row), begin=lambda: event("begin"))
    event("done")
    mask = (state["mask"].astype("uint8") * 255).tobytes()
    if LAZY:
        import hashlib
    event("mask", sha256=hashlib.sha256(mask).hexdigest())
    finish()
    if output := os.getenv("I35_MASK"):
        Path(output).with_suffix(".f32").write_bytes(state["prediction"].tobytes())
        Path(output).write_bytes(mask)


if __name__ == "__main__":
    main()
