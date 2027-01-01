"""DGX 的 Python＋ORT 量測程序，可分別替換前處理、後處理與輸入來源。"""

from time import time

INTERPRETER = time()

import os
from pathlib import Path
import sys
from types import ModuleType

from tools.attribution.jetson import worker


def install(common, environ, pre, post):
    """每個環境變數只替換對應的一段。"""
    if variant := environ.get("I48_PREPROCESS"):
        common.inputs = pre(common, variant)
    if environ.get("I48_POSTPROCESS"):
        common.postprocess = post(common)


def stub_opencv(environ):
    """以空模組取代 cv2，測量不載入 OpenCV 時的啟動時間與記憶體。"""
    if environ.get("I48_STUB_CV2"):
        sys.modules["cv2"] = ModuleType("cv2")


def verified(common):
    """回傳先以實際影像確認逐位元相同的替代寫法。"""
    from tools.attribution.dgx import postprocess, preprocess
    import numpy as np

    case = common.cases()[0]
    images = common.load({**case, "refs": [case["refs"][0]] * 2})

    def pre(module, variant):
        candidate = preprocess.optimized(module, variant)
        preprocess.require_identical(module.inputs(*images), candidate(*images))
        return candidate

    def post(module):
        candidate = postprocess.optimized(module)
        sample = np.random.default_rng(48).normal(0, 2, (1, 3, 448, 448)).astype(np.float32)
        shape = images[0].shape
        preprocess.require_identical({"mask": module.postprocess(sample, shape)}, {"mask": candidate(sample, shape)})
        return candidate

    return pre, post


def replay(common, directory):
    """改讀已完成前處理的張量，排除影像解碼與 cv2 的使用。"""
    import numpy as np

    tensors = {}

    def load(_case):
        tensors.update({key: np.load(directory / f"{key}.npy") for key in ("images", "masks")})
        return np.load(directory / "target.npy"), [], []

    common.load = load
    common.inputs = lambda *_: tensors


def dump(directory):
    import numpy as np
    from tools.onnx_export import common

    directory.mkdir(parents=True, exist_ok=True)
    case = common.cases()[0]
    images = common.load({**case, "refs": [case["refs"][0]]})
    for key, value in {**common.inputs(*images), "target": images[0]}.items():
        np.save(directory / f"{key}.npy", value)


def prepare(common):
    if os.getenv("I48_PREPROCESS") or os.getenv("I48_POSTPROCESS"):
        install(common, os.environ, *verified(common))
    if directory := os.getenv("I48_TENSORS"):
        replay(common, Path(directory))


def main():
    if sys.argv[1] == "--dump":
        dump(Path(sys.argv[2]))
        return
    stub_opencv(os.environ)
    worker.main(prepare, INTERPRETER)


if __name__ == "__main__":
    main()
