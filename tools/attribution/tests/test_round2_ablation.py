import unittest

from tools.attribution import round2_ablation


class AblationTest(unittest.TestCase):
    def test_allocator_flags_change_only_the_allocator_variants(self):
        matrix = round2_ablation.plan()
        self.assertEqual(len(matrix), 72)
        for repeat, n, variant in matrix:
            self.assertIn(n, (1, 2, 4, 8))
            self.assertEqual(bool(round2_ablation.allocator(variant)),
                             variant in {"allocator", "allocator-preallocated", "allocator-blob"})

    def test_requires_identical_bytes_shape_and_dtype(self):
        class Array:
            shape = (1, 3, 4, 4)
            dtype = "float32"

            def __init__(self, data):
                self.data = data

            def tobytes(self):
                return self.data

        reference = {"images": Array(b"a"), "masks": Array(b"b")}
        self.assertEqual(round2_ablation.mismatches(reference, reference), [])
        changed = {**reference, "masks": Array(b"c")}
        self.assertEqual(round2_ablation.mismatches(reference, changed), ["masks"])
