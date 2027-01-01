"""DGX 的 Python＋ORT 量測程序，可替換前處理寫法。"""

import os

from tools.attribution.jetson import worker


def main():
    if variant := os.getenv("I48_PREPROCESS"):
        from tools.attribution.dgx import preprocess
        from tools.onnx_export import common

        case = common.cases()[0]
        images = common.load({**case, "refs": [case["refs"][0]] * 2})
        candidate = preprocess.optimized(common, variant)
        preprocess.require_identical(common.inputs(*images), candidate(*images))
        common.inputs = candidate
    worker.main()


if __name__ == "__main__":
    main()
