"""M7 的 CUDA N=1 精簡程序。與標準組使用相同的解碼、推論及 RSS 協定。"""
import ctypes
import json
import sys
from time import monotonic


def mark(stage):
    print(f"M7 {stage} {monotonic():.9f}", file=sys.stderr, flush=True)


def create_session(ort):
    options = ort.SessionOptions()
    options.add_session_config_entry("session.disable_cpu_ep_fallback", "1")
    providers = [("CUDAExecutionProvider", {"use_tf32": "0"})]
    session = ort.InferenceSession("/models/seggpt_n1.onnx", sess_options=options, providers=providers)
    if session.get_providers()[0] != providers[0][0]:
        raise RuntimeError("M7 未啟用 CUDAExecutionProvider")
    session.disable_fallback()
    return session


def decode(case, cv2):
    def read(name, color):
        image = cv2.imread("/ws/data/testset/" + name, cv2.IMREAD_COLOR if color else cv2.IMREAD_GRAYSCALE)
        if image is None:
            raise ValueError("M7 影像解碼失敗")
        return cv2.cvtColor(image, cv2.COLOR_BGR2RGB) if color else image

    ref = case["refs"][0]
    return read(case["target"], True), read(ref["image"], True), read(ref["mask"], False)


def predict(session, target, ref, mask, np, cv2):
    mean = np.array([0.485, 0.456, 0.406], dtype=np.float32)
    std = np.array([0.229, 0.224, 0.225], dtype=np.float32)
    size = (448, 448)
    images = np.concatenate([cv2.resize(image, size, interpolation=cv2.INTER_LINEAR)
                             for image in (ref, target)])
    mask = cv2.resize((mask > 0).astype(np.uint8) * 255, size, interpolation=cv2.INTER_NEAREST)
    masks = np.repeat(np.concatenate((mask, np.zeros_like(mask)))[..., None], 3, axis=-1)

    def normalize(array):
        tensor = (array.astype(np.float32) / 255 - mean) / std
        return np.ascontiguousarray(tensor[None].transpose(0, 3, 1, 2))

    pred, = session.run(["pred"], {"images": normalize(images), "masks": normalize(masks)})
    rgb = np.clip((pred[0] * std[:, None, None] + mean[:, None, None]) * 255, 0, 255).astype(np.uint8)
    y, x = (np.minimum((np.arange(length, dtype=np.float32) *
                        (np.float32(src) / np.float32(length))).astype(np.intp), src - 1)
            for length, src in zip(target.shape[:2], rgb.shape[1:]))
    return rgb.sum(axis=0)[y[:, None], x] > 255


def main():
    import cv2
    import numpy as np
    import onnxruntime as ort

    if "--imports-only" in sys.argv:
        return
    mark("imports_done")
    with open("/ws/data/testset/cases.json") as stream:
        case = json.load(stream)[0]
    session = create_session(ort)
    mark("session_done")
    trim = ctypes.CDLL(None).malloc_trim
    trim.argtypes = [ctypes.c_size_t]
    trim.restype = ctypes.c_int
    trim(0)
    mark("decode_start")
    images = decode(case, cv2)
    mark("decode_done")
    print("IDLE", flush=True)
    if sys.stdin.readline().strip() != "RUN":
        raise ValueError("RSS 取樣器未送出 RUN")
    print("INFER", flush=True)
    mark("infer_start")
    result = predict(session, *images, np, cv2)
    mark("first_done")
    print("DONE", flush=True)
    if sys.stdin.readline().strip() != "EXIT":
        raise ValueError("RSS 取樣器未送出 EXIT")
    with open("/output/m7.mask", "wb") as stream:
        stream.write(f"{result.shape[0]} {result.shape[1]}\n".encode())
        stream.write(result.tobytes())


if __name__ == "__main__":
    main()
