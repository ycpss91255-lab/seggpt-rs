"""使用既有 PyTorch 參考流程量測暖機批次或第一筆結果。"""

import argparse
import os
from pathlib import Path
import sys


def wait_for(event, expected):
    print(event, flush=True)
    if sys.stdin.readline().strip() != expected:
        raise RuntimeError(f"{event} 後應收到 {expected}")


def main():
    import common
    import torch_ref

    if case_root := os.environ.get("SEGGPT_TESTSET"):
        common.DATA = Path(case_root)

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--n", type=int, required=True, choices=(1, 2))
    parser.add_argument("--output", type=Path)
    parser.add_argument("--cold", action="store_true")
    args = parser.parse_args()
    if not args.cold:
        torch_ref.OUTPUT = args.output
        sys.argv[1:] = ["--n", str(args.n)]
        torch_ref.main()
        return

    precision = os.environ["SEGGPT_PRECISION"]
    case = next(case for case in torch_ref.reference_cases(False, args.n)
                if case["id"] == f"bike-packing-n{args.n}")
    target, refs, masks = torch_ref.load(case)
    ref = torch_ref.backend()
    torch_ref.configure_reference_precision(precision)
    if not str(ref.service._device).startswith("cuda"):
        raise RuntimeError("PyTorch 冷啟動量測需要 CUDA")
    wait_for("IDLE", "RUN")
    print("INFER", flush=True)
    ref.infer(target, refs, masks)
    wait_for("DONE", "EXIT")


if __name__ == "__main__":
    main()
