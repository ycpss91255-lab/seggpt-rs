import importlib.util
import unittest

from tools.attribution.dgx import preprocess


@unittest.skipUnless(importlib.util.find_spec("cv2"), "需要量測容器的 NumPy 與 OpenCV")
class PreprocessTest(unittest.TestCase):
    def test_variants_match_the_baseline_tensors_bit_for_bit(self):
        import numpy as np
        from tools.onnx_export import common

        source = np.random.default_rng(48)
        images = [source.integers(0, 256, (480, 854, 3), dtype=np.uint8) for _ in range(3)]
        masks = [source.integers(0, 2, (480, 854), dtype=np.uint8) for _ in range(2)]
        expected = common.inputs(images[0], images[1:], masks)
        for variant in ("preallocated", "blob"):
            actual = preprocess.optimized(common, variant)(images[0], images[1:], masks)
            for key, value in expected.items():
                self.assertIsInstance(actual[key], np.ndarray, (variant, key))
                self.assertTrue(actual[key].flags.c_contiguous)
                self.assertEqual(actual[key].tobytes(), value.tobytes(), (variant, key))

    def test_a_single_different_value_is_rejected(self):
        import numpy as np

        reference = {"images": np.zeros((2, 3), np.float32)}
        preprocess.require_identical(reference, {"images": reference["images"].copy()})
        changed = reference["images"].copy()
        changed[1, 2] = 1e-7
        with self.assertRaises(ValueError):
            preprocess.require_identical(reference, {"images": changed})
