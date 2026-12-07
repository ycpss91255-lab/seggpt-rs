"""離線產生外部參照模式的 TensorRT 10 EPContext。"""

import argparse
import os
from pathlib import Path
from uuid import uuid4


def providers_for(context, n, output=None, *, model_prefix="seggpt"):
    stem = f"{model_prefix}_n{n}"
    return [
        ("TensorrtExecutionProvider", {
            "trt_engine_cache_enable": "True",
            "trt_engine_cache_path": "engines",
            "trt_engine_cache_prefix": stem,
            "trt_dump_ep_context_model": "True",
            "trt_ep_context_file_path": str(output or context / f"{stem}.onnx"),
            "trt_ep_context_embed_mode": "0",
        }),
        ("CUDAExecutionProvider", {"use_tf32": "0"}),
    ]


def export_context(models, context, n, session_factory, options, *, model_prefix="seggpt"):
    stem = f"{model_prefix}_n{n}"
    suffix = "" if model_prefix == "seggpt" else "_ctx"
    actual = context / f"{stem}{suffix}.onnx"
    pending = context / f".{stem}.{uuid4().hex}.onnx"
    source = models / f"{stem}.onnx"
    exported = models / f"seggpt_n{n}.onnx"
    if model_prefix == "instance" and not source.is_file() and exported.is_file():
        source = exported
    try:
        session = session_factory(
            str(source), sess_options=options,
            providers=providers_for(context, n, output=pending, model_prefix=model_prefix),
        )
        if session.get_providers()[0] != "TensorrtExecutionProvider":
            raise RuntimeError(f"TensorRT EP 初始化失敗：{session.get_providers()}")
        if not pending.is_file():
            raise FileNotFoundError(f"未產生 EPContext：{pending}")
        pending.replace(actual)
    finally:
        pending.unlink(missing_ok=True)
    return actual


def main():
    import onnxruntime as ort

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("models", type=Path)
    parser.add_argument("context", type=Path)
    parser.add_argument("--model-prefix", choices=("seggpt", "instance", "semantic"), default="seggpt")
    args = parser.parse_args()
    models = args.models.resolve()
    context = args.context.resolve()
    context.mkdir(parents=True, exist_ok=True)
    # ORT 將引擎引用保存為相對路徑，工作目錄與 context 模型同層。
    os.chdir(context)
    Path("engines").mkdir(exist_ok=True)
    for n in (1, 2):
        options = ort.SessionOptions()
        options.add_session_config_entry("session.disable_cpu_ep_fallback", "1")
        actual = export_context(
            models, context, n, ort.InferenceSession, options, model_prefix=args.model_prefix,
        )
        print(f"已產生 {actual}", flush=True)


if __name__ == "__main__":
    main()
