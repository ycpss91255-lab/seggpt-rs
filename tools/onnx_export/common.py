"""共用測試資料格式與 NumPy 前後處理。"""
import json
import os
from pathlib import Path

import cv2
import numpy as np


def workspace_root(checkout):
    configured = os.environ.get("SEGGPT_WORKSPACE")
    if configured:
        return Path(configured).resolve()

    checkout = checkout.resolve()
    for directory in (checkout, *checkout.parents):
        if (directory / "data/testset").is_dir():
            return directory

    raise RuntimeError(
        f"找不到工作區。請設定 SEGGPT_WORKSPACE，或在 {checkout} 或其上層建立 data/testset。"
    )


CHECKOUT = Path(__file__).resolve().parents[2]
ROOT = workspace_root(CHECKOUT)
DATA = Path(os.environ.get("SEGGPT_TESTSET", ROOT / "data/testset"))
OUTPUT = Path(os.environ.get("SEGGPT_OUTPUT", ROOT / "output"))
SIDE = 448
MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def read_image(path, color):
    value = cv2.imread(str(path), cv2.IMREAD_COLOR if color else cv2.IMREAD_GRAYSCALE)
    if value is None:
        raise ValueError(f"無法解碼 {path}")
    return cv2.cvtColor(value, cv2.COLOR_BGR2RGB) if color else value


def write_png(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    if not cv2.imwrite(str(path), value):
        raise OSError(f"無法寫入 {path}")


def cases(sweep=False):
    entries = json.loads((DATA / "cases.json").read_text())
    if not sweep:
        return entries
    return [{**entries[0], "id": f"sweep-n{n}", "refs": entries[0]["refs"] * n}
            for n in (1, 2, 4, 8)]


def load(case):
    return (
        read_image(DATA / case["target"], True),
        [read_image(DATA / ref["image"], True) for ref in case["refs"]],
        [read_image(DATA / ref["mask"], False) for ref in case["refs"]],
    )


def resized(target, refs, masks, side=SIDE):
    def linear(image):
        return cv2.resize(image, (side, side), interpolation=cv2.INTER_LINEAR)

    return (
        linear(target),
        [linear(image) for image in refs],
        [cv2.resize((mask > 0).astype(np.uint8) * 255, (side, side),
                    interpolation=cv2.INTER_NEAREST) for mask in masks],
    )


def inputs(target, refs, masks, side=SIDE):
    target, refs, masks = resized(target, refs, masks, side)
    images = np.stack([np.concatenate((ref, target)) for ref in refs])
    masks = np.stack([np.concatenate((mask, np.zeros_like(mask))) for mask in masks])
    masks = np.repeat(masks[..., None], 3, axis=-1)

    def normalize(array):
        return np.ascontiguousarray(((array.astype(np.float32) / 255 - MEAN) / STD)
                                    .transpose(0, 3, 1, 2))

    return {"images": normalize(images), "masks": normalize(masks)}



def postprocess(pred, shape):
    rgb = np.clip((pred[0] * STD[:, None, None] + MEAN[:, None, None]) * 255,
                  0, 255).astype(np.uint8)
    height, width = rgb.shape[1:]
    y, x = (np.minimum((np.arange(size, dtype=np.float32) *
                        (np.float32(src) / np.float32(size))).astype(np.intp), src - 1)
            for size, src in zip(shape[:2], (height, width)))
    return rgb.sum(axis=0)[y[:, None], x] > 255


def save_result(directory, case, mask, pred, latency):
    path = directory / case["id"]
    write_png(path / "mask.png", mask.astype(np.uint8) * 255)
    pred.astype("<f4").tofile(path / "pred.f32")
    write_json(path / "latency.json", latency)
