"""匯出 Rust API 測試所需的固定模式與 prompt 數模型。"""
import argparse

import torch_model
from common import OUTPUT
from export_onnx import Inference, SIDE, export_graph

def model_fixture(model, n, mode):
    graph = Inference(model, n).eval()
    if mode == "semantic":
        graph.seg_type.zero_()
    return graph


def export_fixture(n, mode):
    torch = torch_model.torch
    torch.set_num_threads(4)
    graph = model_fixture(torch_model.load_model(), n, mode)
    shape = (n, 3, 2 * SIDE, SIDE)
    directory = OUTPUT / "i39" / "models"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{mode}_n{n}.onnx"
    temporary = path.with_suffix(".partial.onnx")
    export_graph(graph, (torch.zeros(shape), torch.zeros(shape)), temporary)
    temporary.replace(path)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", choices=("instance", "semantic"), required=True)
    parser.add_argument("--n", type=int, required=True)
    args = parser.parse_args()
    if args.n < 1:
        parser.error("--model 需要正整數 --n")
    export_fixture(args.n, args.model)


if __name__ == "__main__":
    main()
