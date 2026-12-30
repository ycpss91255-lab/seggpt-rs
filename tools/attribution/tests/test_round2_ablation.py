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

    def test_decompose_only_equivalent_inputs_in_each_round(self):
        self.assertTrue(hasattr(round2_ablation, "decompose"))
        values = {"baseline": 22, "allocator": 19, "preallocated": 17,
                  "allocator-preallocated": 16, "blob": None, "allocator-blob": 11}
        parts = round2_ablation.decompose(values, 10)
        self.assertEqual(parts["preallocated"], {
            "allocator_ms": 3, "implementation_ms": 3, "remaining_ms": 6,
            "implementation_alone_ms": 5, "interaction_ms": -2, "total_ms": 12})
        self.assertIsNone(parts["blob"])
        self.assertIsNone(round2_ablation.decompose(values, None)["preallocated"])

    def test_reject_extra_input_tensor(self):
        self.assertEqual(round2_ablation.mismatches({}, {"extra": 1}), ["extra"])
