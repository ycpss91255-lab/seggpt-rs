"""以匯出模型產生 PyTorch FP32 的遮罩與原始預測。"""

import argparse
from time import perf_counter

from common import DATA, OUTPUT, cases, inputs, load, postprocess, save_result
from export_onnx import Inference
from torch_model import load_model, torch


@torch.inference_mode()
def predict(model, target, refs, masks, device):
    side = model._width
    wrapper = Inference(model, len(refs), side).eval().to(device)
    normalized = inputs(target, refs, masks, side)
    pred = wrapper(*(torch.from_numpy(normalized[name]).to(device) for name in ("images", "masks")))
    return pred.cpu().numpy()


def configure_reference_precision(precision):
    torch.backends.cudnn.allow_tf32 = precision == "tf32"
    torch.backends.cuda.matmul.allow_tf32 = precision == "tf32"


def reference_cases(sweep, n):
    selected = cases(sweep)
    return selected if n is None else [case for case in selected if len(case["refs"]) == n]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--sweep", action="store_true")
    parser.add_argument("--n", type=int, choices=(1, 2, 4, 8))
    args = parser.parse_args()
    torch.set_num_threads(4)
    configure_reference_precision("fp32")
    device = torch.device("cpu")
    model = load_model()
    for case in reference_cases(args.sweep, args.n):
        target, refs, masks = load(case)
        start = perf_counter()
        pred = predict(model, target, refs, masks, device)
        mask = postprocess(pred, target.shape)
        elapsed = (perf_counter() - start) * 1000
        save_result(OUTPUT / "torch-fp32", case, mask, pred, {"end_to_end_ms": [elapsed]})
        print(case["id"], flush=True)


if __name__ == "__main__":
    main()
