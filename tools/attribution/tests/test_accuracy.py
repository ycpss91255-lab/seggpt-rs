import unittest

from tools.attribution import accuracy


class AccuracyTest(unittest.TestCase):
    def test_mask_scores_report_pixel_agreement_iou_and_threshold(self):
        self.assertEqual(accuracy.mask_scores(bytes([0, 1, 1, 0]), bytes([0, 1, 0, 1])), {
            "agreement": 0.5, "iou": 1 / 3, "passed": False,
        })

    def test_all_background_is_a_perfect_match(self):
        self.assertEqual(accuracy.mask_scores(b"\0", b"\0"), {
            "agreement": 1.0, "iou": 1.0, "passed": True,
        })

    def test_different_image_sizes_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "遮罩大小"):
            accuracy.mask_scores(b"\0", b"\0\0")

    def test_compare_bytes_reports_length_and_content_mismatches(self):
        self.assertEqual(accuracy.byte_differences(b"123", b"1435"), 2)
        self.assertEqual(accuracy.byte_differences(b"\xff\0", b"\xff\0"), 0)
