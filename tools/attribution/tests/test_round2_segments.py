import unittest

from tools.attribution import round2_segments


class SegmentPlanTest(unittest.TestCase):
    def test_plan_contains_three_interleaved_procedure_pairs_per_setting(self):
        plan = round2_segments.plan()
        self.assertEqual(len(plan), 48)
        first_settings = [(plan[offset][1].ep, plan[offset][1].n) for offset in (0, 16, 32)]
        self.assertEqual(len(set(first_settings)), 3)
        first_languages = {}
        for (repeat, first), (second_repeat, second) in zip(plan[::2], plan[1::2]):
            self.assertEqual(repeat, second_repeat)
            self.assertEqual((first.ep, first.n), (second.ep, second.n))
            self.assertEqual({first.language, second.language}, {"python", "rust"})
            first_languages.setdefault((first.ep, first.n), []).append(first.language)
        self.assertEqual(
            set(first_languages),
            {(ep, n) for ep in ("cuda-tf32", "tensorrt-context") for n in (1, 2, 4, 8)},
        )
        for order in first_languages.values():
            self.assertEqual(len(order), 3)
            self.assertEqual(order[0], order[2])
            self.assertNotEqual(order[0], order[1])

    def test_report_keeps_procedure_pairs_and_rust_minus_python_sign(self):
        results = {}
        for repeat, step in round2_segments.plan():
            p50 = 10 + repeat if step.language == "python" else 10
            results[step.ep, step.n, repeat, step.language] = {
                metric: {"p50_ms": p50, "p90_ms": p50 + 1, "p99_ms": p50 + 2}
                for metric in ("preprocess_ms", "session_ms", "postprocess_ms", "end_to_end_ms")
            }
        report = round2_segments.summarize(results)
        self.assertEqual(len(report), 8)
        self.assertEqual(report[0]["metrics"]["preprocess_ms/p50_ms"], {
            "python_rust_ms": [(11, 10), (12, 10), (13, 10)],
            "rust_minus_python_ms": (-2, -3, -1),
        })
