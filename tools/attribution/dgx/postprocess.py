"""Python 後處理與回應編碼的替代寫法，輸出須與基準逐位元相同。"""


def optimized(common):
    import numpy as np

    mean = common.MEAN[:, None, None]
    std = common.STD[:, None, None]

    def nearest(size, source):
        scale = np.float32(source) / np.float32(size)
        return np.minimum((np.arange(size, dtype=np.float32) * scale).astype(np.intp), source - 1)

    def postprocess(prediction, shape):
        rgb = np.multiply(prediction[0], std)
        np.add(rgb, mean, out=rgb)
        np.multiply(rgb, np.float32(255), out=rgb)
        np.clip(rgb, 0, 255, out=rgb)
        # 先在模型解析度完成門檻判斷，放大時只搬移布林值。
        channels = rgb.astype(np.uint8)
        total = channels[0].astype(np.uint16)
        total += channels[1]
        total += channels[2]
        mask = total > 255
        return mask.take(nearest(shape[0], mask.shape[0]), 0).take(nearest(shape[1], mask.shape[1]), 1)

    return postprocess


def encode(mask):
    """將布林遮罩直接編成 JSON 陣列，不經過 Python 布林物件串列。"""
    import numpy as np

    # 遮罩由連續區段組成，逐段重複對應字串。
    values = mask.ravel()
    edges = [0, *(np.flatnonzero(values[1:] != values[:-1]) + 1).tolist(), values.size]
    return b"[" + b"".join((b"true," if values[start] else b"false,") * (end - start)
                           for start, end in zip(edges, edges[1:]))[:-1] + b"]"
