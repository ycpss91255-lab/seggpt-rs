"""Python 與 Rust 對照實驗共用模型及計時邊界。"""
import argparse
from collections import defaultdict
import os
from pathlib import Path
import sys
from time import perf_counter

from tools.attribution.sampling import latency, load_summary


TIMING_KEYS = ("preprocess_ms", "session_ms", "postprocess_ms", "end_to_end_ms")


def n8_arena_bytes():
    """N=8 CUDA arena 上限；預設 15 GiB，統一記憶體的 Jetson 以環境變數調高。"""
    value = os.environ.get("SEGGPT_N8_ARENA_BYTES", str(15 * 1024**3))
    if not value.isdigit() or int(value) <= 0:
        raise ValueError(f"SEGGPT_N8_ARENA_BYTES 須為正整數：{value!r}")
    return int(value)


def session_config(model_dir, n, ep):
    path = model_dir / f"seggpt_n{n}.onnx"
    if ep == "cpu":
        return path, ["CPUExecutionProvider"]
    cuda = {"use_tf32": "1" if ep == "cuda-tf32" else "0"}
    if n >= 4:
        cuda.update(arena_extend_strategy="kSameAsRequested", cudnn_conv_algo_search="HEURISTIC")
    if n == 8:
        cuda.update(cudnn_conv_use_max_workspace="0", gpu_mem_limit=str(n8_arena_bytes()))
    providers = [("CUDAExecutionProvider", cuda)]
    if ep == "tensorrt-context":
        providers.insert(0, "TensorrtExecutionProvider")
    return path, providers


def create_session(ort, path, providers, options):
    session = ort.InferenceSession(str(path), sess_options=options, providers=providers)
    primary = providers[0]
    if isinstance(primary, tuple):
        primary = primary[0]
    if session.get_providers()[0] != primary:
        raise RuntimeError(f"預期 {primary}，實際 providers 為 {session.get_providers()}")
    session.disable_fallback()
    return session


def select_cases(cases, sweep):
    if sweep is None:
        return cases
    first = cases[0]
    return [{"id": f"sweep-n{sweep}", "target": first["target"],
             "refs": [first["refs"][0]] * sweep}]


def predict(common, session, images):
    start = perf_counter()
    inputs = common.inputs(*images)
    run_start = perf_counter()
    prediction, = session.run(["pred"], inputs)
    run_end = perf_counter()
    mask = common.postprocess(prediction, images[0].shape)
    finish = perf_counter()
    return mask, prediction, {
        "preprocess_ms": (run_start - start) * 1000,
        "session_ms": (run_end - run_start) * 1000,
        "postprocess_ms": (finish - run_end) * 1000,
        "end_to_end_ms": (finish - start) * 1000,
    }


def run_cases(common, cases, session_factory, output, *, warmup, samples, marker_stream=None):
    if warmup < 0 or samples < 1:
        raise ValueError("暖機次數須為非負數，量測次數須大於零")
    groups = defaultdict(list)
    for case in cases:
        groups[len(case["refs"])].append(case)
    for n, group in sorted(groups.items()):
        session = session_factory(n)
        for case in group:
            images = common.load(case)
            timings = {key: [] for key in TIMING_KEYS}
            during = []
            for _ in range(warmup):
                predict(common, session, images)
            before = os.getloadavg()[0]
            if marker_stream is not None:
                print("I31_INFERENCE_BEGIN", file=marker_stream, flush=True)
            for _ in range(samples):
                mask, pred, timing = predict(common, session, images)
                for key, values in timings.items():
                    values.append(timing[key])
                during.append(os.getloadavg()[0])
            if marker_stream is not None:
                print("I31_INFERENCE_END", file=marker_stream, flush=True)
            common.save_result(output, case, mask, pred, {
                **timings,
                "warmup": warmup,
                "statistics": {key: latency(values) for key, values in timings.items()},
                "loadavg_1m": load_summary(before, during, os.getloadavg()[0]),
            })
        del session


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--models", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--output", type=Path)
    mode.add_argument("--measure-case", help="由 RSS 取樣器執行單一案例")
    parser.add_argument("--warmup", type=int, default=0)
    parser.add_argument("--samples", type=int, default=1)
    parser.add_argument("--threads", type=int)
    parser.add_argument("--ep", choices=("cpu", "cuda", "cuda-tf32", "tensorrt-context"),
                        default="cpu")
    parser.add_argument("--sweep", type=int, choices=(1, 2, 4, 8))
    args = parser.parse_args()

    import onnxruntime as ort
    from tools.onnx_export import common

    def session_factory(n):
        path, providers = session_config(args.models, n, args.ep)
        options = ort.SessionOptions()
        if args.threads is not None or args.ep == "cpu":
            options.intra_op_num_threads = args.threads if args.threads is not None else 32
        if args.ep == "cpu" and args.threads is not None:
            options.inter_op_num_threads = 1
        if args.ep != "cpu":
            options.add_session_config_entry("session.disable_cpu_ep_fallback", "1")
        session = create_session(ort, path, providers, options)
        if args.ep != "cpu" and args.measure_case is None:
            from tools.attribution.memory import trim_glibc
            trim_glibc()
        return session

    cases = select_cases(common.cases(), args.sweep)
    if args.measure_case is not None:
        from tools.attribution.memory import first_inference

        selected = next((case for case in cases if case["id"] == args.measure_case), None)
        if selected is None:
            parser.error(f"找不到案例 {args.measure_case}")
        images = common.load(selected)
        first_inference(lambda: session_factory(len(selected["refs"])),
                        lambda session: predict(common, session, images))
        return

    run_cases(common, cases, session_factory, args.output,
              warmup=args.warmup, samples=args.samples,
              marker_stream=sys.stdout if os.getenv("SEGGPT_I31_TIMED") else None)


if __name__ == "__main__":
    main()
