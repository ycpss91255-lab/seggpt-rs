"""Python 前處理的替代寫法，輸出須與基準逐位元相同。"""


def optimized(common, variant):
    import cv2
    import numpy as np

    mean = common.MEAN.reshape(1, 3, 1, 1)
    std = common.STD.reshape(1, 3, 1, 1)

    def normalize(tensor):
        np.divide(tensor, np.float32(255), out=tensor)
        np.subtract(tensor, mean, out=tensor)
        np.divide(tensor, std, out=tensor)
        return tensor

    def blob(target, refs, masks):
        target, refs, masks = common.resized(target, refs, masks)
        pairs = [np.concatenate((ref, target)) for ref in refs]
        labels = [cv2.merge([np.concatenate((mask, np.zeros_like(mask)))] * 3) for mask in masks]
        return {"images": normalize(cv2.dnn.blobFromImages(pairs)),
                "masks": normalize(cv2.dnn.blobFromImages(labels))}

    def preallocated(target, refs, masks):
        target, refs, masks = common.resized(target, refs, masks)
        side = target.shape[0]
        images = np.empty((len(refs), 3, 2 * side, side), dtype=np.float32)
        labels = np.zeros_like(images)
        for index, (ref, mask) in enumerate(zip(refs, masks)):
            images[index, :, :side] = ref.transpose(2, 0, 1)
            images[index, :, side:] = target.transpose(2, 0, 1)
            labels[index, :, :side] = mask
        return {"images": normalize(images), "masks": normalize(labels)}

    return {"blob": blob, "preallocated": preallocated}[variant]


def require_identical(reference, candidate):
    for key, expected in reference.items():
        actual = candidate[key]
        if (actual.dtype, actual.shape) != (expected.dtype, expected.shape) or (
                actual.tobytes() != expected.tobytes()):
            raise ValueError(f"{key} 與基準前處理不同")
