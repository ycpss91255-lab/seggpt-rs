import unittest

from tools.attribution import round2_m1


class HttpMatrixTest(unittest.TestCase):
    def test_runs_ninety_six_processes_and_alternates_first_language(self):
        runs = round2_m1.plan()
        self.assertEqual(len(runs), 96)
        orders = {}
        for first, second in zip(runs[::2], runs[1::2]):
            self.assertEqual(first.setting, second.setting)
            orders.setdefault(first.setting, []).append(first.language)
        self.assertEqual(len(orders), 16)
        for order in orders.values():
            self.assertNotEqual(order[0], order[1])
            self.assertEqual(order[0], order[2])

    def test_uses_a_common_load_below_the_slower_pilot(self):
        self.assertEqual(round2_m1.common_rate([5, 2]), 1.6)
        with self.assertRaises(ValueError):
            round2_m1.common_rate([5, 0])

    def test_summary_keeps_error_rate_peak_rss_and_missing_gpu_status(self):
        import json
        from pathlib import Path
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            (target / "result.json").write_text(json.dumps({
                "rss": [{"rss_kib": 10}, {"rss_kib": 20}],
                "minutes": [{"offered": 8, "errors": 2}],
            }))
            result = round2_m1.summarize(target)
            self.assertEqual(result["error_rate"], 0.25)
            self.assertEqual(result["rss_peak_kib"], 20)
            self.assertTrue(result["gpu"]["status"])
