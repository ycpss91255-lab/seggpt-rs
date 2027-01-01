"""從預建的完整 FP32 TensorRT engine 建立 ORT EPContext。"""

import argparse
import os
from pathlib import Path


def engine(directory):
    candidates = sorted(directory.glob("*.engine"))
    if len(candidates) != 1:
        raise ValueError(f"完整圖預期一份 engine，實際有 {len(candidates)} 份")
    return candidates[0]


def workspace_limit(text):
    """--workspace-gib：正整數為上限（GiB），0 表示不設上限、交給 TensorRT。"""
    value = int(text)
    if value < 0:
        raise ValueError("--workspace-gib 不可為負數")
    return value or None


def build_provider(directory, *, level, workspace_gib):
    options = {
        "trt_fp16_enable": "False",
        "trt_builder_optimization_level": str(level),
        "trt_detailed_build_log": "True",
        "trt_engine_cache_enable": "True",
        "trt_engine_cache_path": str(directory),
    }
    if workspace_gib is not None:
        options["trt_max_workspace_size"] = str(workspace_gib * 1024**3)
    return "TensorrtExecutionProvider", options


def build(model, directory, *, level, workspace_gib):
    import onnxruntime as ort

    directory.mkdir(parents=True, exist_ok=True)
    options = ort.SessionOptions()
    options.add_session_config_entry("session.disable_cpu_ep_fallback", "1")
    provider = build_provider(directory, level=level, workspace_gib=workspace_gib)
    session = ort.InferenceSession(str(model), sess_options=options, providers=[provider])
    if session.get_providers()[0] != provider[0]:
        raise RuntimeError(f"TensorRT EP 載入失敗：{session.get_providers()}")
    session.disable_fallback()


def wrap(n, source, output):
    from onnx import TensorProto, helper, save

    output.mkdir(parents=True, exist_ok=True)
    link = output / f"engine_n{n}.engine"
    target = os.path.relpath(source.resolve(), output.resolve())
    if not link.is_symlink() or os.readlink(link) != target:
        link.symlink_to(target)
    shape = (n, 3, 896, 448)
    inputs = [helper.make_tensor_value_info(name, TensorProto.FLOAT, shape)
              for name in ("images", "masks")]
    pred = helper.make_tensor_value_info("pred", TensorProto.FLOAT, (1, 3, 448, 448))
    node = helper.make_node("EPContext", ["images", "masks"], ["pred"],
                            domain="com.microsoft", source="TensorrtExecutionProvider",
                            ep_cache_context=link.name, embed_mode=0, main_context=1)
    graph = helper.make_graph([node], "seggpt_jetson_fp32", inputs, [pred])
    model = helper.make_model(graph, ir_version=9, opset_imports=[
        helper.make_opsetid("", 17), helper.make_opsetid("com.microsoft", 1),
    ])
    save(model, output / f"context_n{n}.onnx")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("n", type=int, choices=(1, 2, 4, 8))
    parser.add_argument("engine_dir", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--build", type=Path)
    parser.add_argument("--builder-level", type=int, choices=range(6), default=0)
    parser.add_argument("--workspace-gib", type=workspace_limit, default=2,
                        help="workspace 上限（GiB）；0 表示不設上限")
    args = parser.parse_args()
    if args.build:
        build(args.build, args.engine_dir, level=args.builder_level, workspace_gib=args.workspace_gib)
    wrap(args.n, engine(args.engine_dir), args.output)


if __name__ == "__main__":
    main()
