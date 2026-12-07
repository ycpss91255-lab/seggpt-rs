"""以既有外部參照格式預建單一 N 的 TensorRT EPContext。"""
import argparse
import os
from pathlib import Path

from tools.rust_memory.prebuild import export_context


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("models", type=Path)
    parser.add_argument("contexts", type=Path)
    parser.add_argument("n", type=int, choices=(1, 2, 4, 8))
    args = parser.parse_args()

    import onnxruntime as ort

    models = args.models.resolve()
    contexts = args.contexts.resolve()
    if (contexts / f"seggpt_n{args.n}.onnx").exists():
        parser.error("已存在 EPContext，請使用新的輸出目錄")
    os.chdir(contexts)
    Path("engines").mkdir(exist_ok=True)
    options = ort.SessionOptions()
    options.add_session_config_entry("session.disable_cpu_ep_fallback", "1")
    path = export_context(models, contexts, args.n, ort.InferenceSession, options)
    print(path, flush=True)


if __name__ == "__main__":
    main()
