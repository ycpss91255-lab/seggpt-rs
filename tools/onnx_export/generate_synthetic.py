from pathlib import Path

import onnx
from onnx import TensorProto, helper


def main():
    graph = helper.make_graph(
        [
            helper.make_node("Slice", ["images", "starts", "ends", "axes"], ["target"]),
            helper.make_node("ReduceMean", ["target"], ["pred"], axes=[0], keepdims=1),
        ],
        "synthetic_instance_n1",
        [
            helper.make_tensor_value_info(name, TensorProto.FLOAT, [1, 3, 896, 448])
            for name in ("images", "masks")
        ],
        [helper.make_tensor_value_info("pred", TensorProto.FLOAT, [1, 3, 448, 448])],
        [
            helper.make_tensor("starts", TensorProto.INT64, [1], [448]),
            helper.make_tensor("ends", TensorProto.INT64, [1], [896]),
            helper.make_tensor("axes", TensorProto.INT64, [1], [2]),
        ],
    )
    model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 17)])
    onnx.checker.check_model(model)
    output = Path(__file__).resolve().parents[2] / "rust/seggpt_rs/tests/fixtures/synthetic"
    output.mkdir(parents=True, exist_ok=True)
    onnx.save(model, output / "instance_n1.onnx")


if __name__ == "__main__":
    main()
