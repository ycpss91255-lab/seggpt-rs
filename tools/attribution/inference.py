"""Python 與 Rust 對照實驗共用模型及計時邊界。"""
import argparse
from collections import defaultdict
import os
from pathlib import Path
from time import perf_counter

from tools.attribution.sampling import latency, load_summary


def session_config(model_dir, n, ep):
    if ep != "cpu":
        raise ValueError(f"階段一僅支援 CPU EP，收到 {ep}")
    return model_dir / f"seggpt_n{n}.onnx", ["CPUExecutionProvider"]


def predict(common, session, images):
    start = perf_counter()
    inputs = common.inputs(*images)
    run_start = perf_counter()
    prediction, = session.run(["pred"], inputs)
    run_end = perf_counter()
    mask = common.postprocess(prediction, images[0].shape)
    return mask, prediction, {
        "session_ms": (run_end - run_start) * 1000,
        "end_to_end_ms": (perf_counter() - start) * 1000,
    }


def run_cases(common, cases, session_factory, output, *, warmup, samples):
    if warmup < 0 or samples < 1:
        raise ValueError("暖機次數須為非負數，量測次數須大於零")
    groups = defaultdict(list)
    for case in cases:
        groups[len(case["refs"])].append(case)
    for n, group in sorted(groups.items()):
        session = session_factory(n)
        for case in group:
            images = common.load(case)
            timings = {"session_ms": [], "end_to_end_ms": []}
            during = []
            for _ in range(warmup):
                predict(common, session, images)
            before = os.getloadavg()[0]
            for _ in range(samples):
                mask, pred, timing = predict(common, session, images)
                for key, values in timings.items():
                    values.append(timing[key])
                during.append(os.getloadavg()[0])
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
    parser.add_argument("--threads", type=int, default=32)
    args = parser.parse_args()

    import onnxruntime as ort
    from tools.onnx_export import common

    def session_factory(n):
        path, providers = session_config(args.models, n, "cpu")
        options = ort.SessionOptions()
        options.intra_op_num_threads = args.threads
        return ort.InferenceSession(str(path), sess_options=options, providers=providers)

    cases = common.cases()
    if args.measure_case is not None:
        from tools.attribution.memory import first_inference

        selected = next((case for case in cases if case["id"] == args.measure_case), None)
        if selected is None:
            parser.error(f"找不到案例 {args.measure_case}")
        first_inference(lambda: session_factory(len(selected["refs"])),
                        lambda session: predict(common, session, common.load(selected)))
        return

    run_cases(common, cases, session_factory, args.output,
              warmup=args.warmup, samples=args.samples)


if __name__ == "__main__":
    main()
