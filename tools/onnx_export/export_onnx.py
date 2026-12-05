"""匯出固定 prompt 數的推論圖。"""
import argparse

from torch.onnx import symbolic_helper, symbolic_opset11

from common import OUTPUT
from torch_model import load_model, torch

SIDE = 448


class Inference(torch.nn.Module):
    def __init__(self, model, n, side=SIDE):
        super().__init__()
        self.model = model
        self.side = side
        self.merge = 0 if n > 1 else -1
        masked = torch.zeros((1, 2 * (side // 16) ** 2), dtype=torch.bool)
        masked[:, masked.shape[1] // 2:] = True
        self.register_buffer("masked", masked)
        self.register_buffer("seg_type", torch.ones((n, 1), dtype=torch.uint8))

    def forward(self, images, masks):
        pred, _ = self.model(images, masks, bool_masked_pos=self.masked,
                             seg_type=self.seg_type, merge_between_batch=self.merge)
        return self.model.unpatchify(pred)[0:1, :, self.side:, :]


def export_index_put(graph, data, indices, values, accumulate):
    # SegGPT 以二維布林索引將同一個 type token 指派給多個 prompt。
    # 預設 legacy exporter 的 ScatterND 不會廣播這組更新值。
    masks = (symbolic_helper._unpack_list(indices)
             if symbolic_helper._is_packed_list(indices) else [indices])
    if len(masks) != 1:
        return symbolic_opset11.index_put(graph, data, indices, values, accumulate)
    mask = masks[0]
    token_shape = symbolic_helper._get_tensor_sizes(values)
    data_shape = symbolic_helper._get_tensor_sizes(data)
    if (
        not symbolic_helper._parse_arg(accumulate, "b")
        and symbolic_helper._is_bool(mask)
        and symbolic_helper._get_tensor_rank(mask) == 2
        and data_shape is not None
        and len(data_shape) == 4
        and token_shape is not None
        and len(token_shape) == 1
        and data_shape[2:] == [1, token_shape[0]]
    ):
        selector = symbolic_helper._unsqueeze_helper(graph, mask, [2, 3])
        return graph.op("Where", selector, values, data)

    return symbolic_opset11.index_put(graph, data, indices, values, accumulate)


def export_graph(model, inputs, path):
    opset = 17
    operator = "aten::index_put"
    torch.onnx.register_custom_op_symbolic(operator, export_index_put, opset)
    try:
        with torch.no_grad():
            torch.onnx.export(model, inputs, str(path), input_names=["images", "masks"],
                              output_names=["pred"], dynamo=False, opset_version=opset)
    finally:
        torch.onnx.unregister_custom_op_symbolic(operator, opset)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--n", type=int, choices=(1, 2, 4, 8), required=True)
    n = parser.parse_args().n
    torch.set_num_threads(4)
    model = Inference(load_model(), n).eval()
    shape = (n, 3, SIDE * 2, SIDE)
    path = OUTPUT / "onnx" / f"seggpt_n{n}.onnx"
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".partial.onnx")
    export_graph(model, (torch.zeros(shape), torch.zeros(shape)), temporary)
    temporary.replace(path)
    print(f"已匯出 {path}")


if __name__ == "__main__":
    main()
