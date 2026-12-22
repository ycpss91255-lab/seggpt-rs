from importlib.util import find_spec
from pathlib import Path
import unittest
from unittest.mock import patch

from tools.attribution import desktop


class FinalSupplementTest(unittest.TestCase):
    def test_segmented_pairs_alternate_and_remain_warm_runs(self):
        self.assertIsNotNone(find_spec("tools.attribution.final_supplement"))
        from tools.attribution import final_supplement
        runs = final_supplement.segmented_plan()
        self.assertEqual(len(runs), 24)
        for index in range(0, 24, 2):
            (round_a, a), (round_b, b) = runs[index:index + 2]
            self.assertEqual((round_a, a.n, a.ep, a.round), (round_b, b.n, "cuda", 0))
            self.assertNotEqual(a.language, b.language)
        for n in (1, 2, 4, 8):
            order = [a.language for _, a in runs[::2] if a.n == n]
            self.assertEqual(len(order), 3)
            self.assertNotEqual(order[0], order[1])
            self.assertEqual(order[0], order[2])

    def test_telemetry_interleaves_n_and_never_repeats_adjacent_configuration(self):
        self.assertIsNotNone(find_spec("tools.attribution.final_supplement"))
        from tools.attribution import final_supplement
        runs = final_supplement.telemetry_plan()
        self.assertEqual([run.n for run in runs], [1, 2] * 7)
        settings = [(run.configuration, run.allocator) for run in runs]
        self.assertEqual(len(set(settings)), 7)
        self.assertEqual(len({(r.n, r.configuration, r.allocator) for r in runs}), 14)
        self.assertTrue(all(a != b for a, b in zip(settings, settings[1:])))
        self.assertTrue(all(run.round == 0 for run in runs))

    def test_start_gpu_temperature_keeps_explicit_utc_timestamp(self):
        self.assertTrue(callable(getattr(desktop, "gpu_start_temperature", None)))
        with patch.object(desktop.subprocess, "check_output",
                          return_value="2026/12/08 08:00:00.100, 41\n") as query:
            self.assertEqual(desktop.gpu_start_temperature(), {
                "timestamp_utc": "2026/12/08 08:00:00.100", "temperature_c": 41.0,
            })
        self.assertEqual(query.call_args.kwargs["env"]["TZ"], "UTC")

    def test_comparison_flags_only_changes_over_five_percent(self):
        from tools.attribution import final_supplement
        self.assertTrue(callable(getattr(final_supplement, "compare_segment", None)))
        baseline = {"statistics": {"end_to_end_ms": {"p50_ms": 100},
                                   "session_ms": {"p50_ms": 80}}}
        current = {"statistics": {"end_to_end_ms": {"p50_ms": 105},
                                  "session_ms": {"p50_ms": 81}}}
        self.assertFalse(final_supplement.compare_segment(baseline, current)["over_five_percent"])
        current["statistics"]["end_to_end_ms"]["p50_ms"] = 106
        comparison = final_supplement.compare_segment(baseline, current)
        self.assertTrue(comparison["over_five_percent"])
        self.assertEqual(comparison["session_delta_ms"], 1)
