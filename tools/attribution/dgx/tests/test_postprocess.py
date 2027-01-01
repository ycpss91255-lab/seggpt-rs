import importlib.util
import unittest

from tools.attribution.dgx import postprocess


@unittest.skipUnless(importlib.util.find_spec("cv2"), "需要量測容器的 NumPy 與 OpenCV")
class PostprocessTest(unittest.TestCase):
    def test_fast_mask_matches_the_baseline_bit_for_bit(self):
        import numpy as np
        from tools.onnx_export import common

        source = np.random.default_rng(48)
        fast = postprocess.optimized(common)
        for shape in ((480, 854, 3), (100, 120, 3), (448, 448, 3)):
            prediction = source.normal(0, 2, (1, 3, 448, 448)).astype(np.float32)
            expected = common.postprocess(prediction, shape)
            actual = fast(prediction.copy(), shape)
            self.assertIsInstance(actual, np.ndarray)
            self.assertEqual((actual.dtype, actual.shape), (expected.dtype, expected.shape))
            self.assertEqual(actual.tobytes(), expected.tobytes())
            self.assertTrue(0 < actual.mean() < 1)

    def test_encoded_response_matches_the_json_encoder(self):
        import json
        import numpy as np

        mask = np.array([[True, False, False], [False, True, True]])
        self.assertEqual(postprocess.encode(mask), json.dumps(mask.ravel().tolist(), separators=(",", ":")).encode())
