"""在共用 Python 環境量測 eager、ORT 配置與外部權重。"""
import argparse
from pathlib import Path
import sys

from tools.attribution import inference, memory


class EagerSession:
    def __init__(self, from_numpy, model, device):
        self.from_numpy = from_numpy
        self.model = model
        self.device = device

    def run(self, names, feeds):
        inputs = (self.from_numpy(feeds[key]).to(self.device) for key in ("images", "masks"))
        return [self.model(*inputs).cpu().numpy()]


def eager_session(n):
    from export_onnx import Inference
    from torch_model import load_model, torch

    torch.backends.cudnn.allow_tf32 = False
    torch.backends.cuda.matmul.allow_tf32 = False
    model = Inference(load_model(), n).eval().to("cuda")
    return EagerSession(torch.from_numpy, torch.inference_mode()(model), "cuda")


def ort_session(ort, models, n, configuration):
    ep = "tensorrt-context" if configuration == "tensorrt-context" else "cuda"
    path, providers = inference.session_config(models, n, ep)
    options = ort.SessionOptions()
    options.add_session_config_entry("session.disable_cpu_ep_fallback", "1")
    if configuration == "external-direct":
        options.add_session_config_entry("session.use_external_initializer_file_buffers_directly", "1")
    if configuration == "tensorrt-cache":
        providers.insert(0, ("TensorrtExecutionProvider", {
            "trt_engine_cache_enable": "True",
            "trt_engine_cache_path": "engines",
            "trt_engine_cache_prefix": f"seggpt_n{n}",
            "trt_fp16_enable": "False",
        }))
    return inference.create_session(ort, path, providers, options)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--configuration", required=True, choices=(
        "eager", "cuda", "external-default", "external-direct", "tensorrt-cache", "tensorrt-context",
    ))
    parser.add_argument("--models", type=Path, required=True)
    parser.add_argument("--n", type=int, choices=(1, 2, 4, 8), required=True)
    parser.add_argument("--allocator", choices=("baseline", "trim"), required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--output", type=Path)
    mode.add_argument("--measure", action="store_true")
    args = parser.parse_args()

    from tools.onnx_export import common

    def setup(n):
        if args.configuration == "eager":
            return eager_session(n)
        import onnxruntime as ort
        return ort_session(ort, args.models, n, args.configuration)

    def trim():
        if args.allocator == "trim":
            memory.trim_glibc()

    def warmed_setup(n):
        session = setup(n)
        trim()
        return session

    cases = inference.select_cases(common.cases(), args.n)
    if args.measure:
        images = common.load(cases[0])
        memory.first_inference(
            lambda: setup(args.n),
            lambda session: inference.predict(common, session, images),
            trim=trim,
        )
    else:
        inference.run_cases(common, cases, warmed_setup, args.output, warmup=5, samples=100,
                            marker_stream=sys.stdout)


if __name__ == "__main__":
    main()
