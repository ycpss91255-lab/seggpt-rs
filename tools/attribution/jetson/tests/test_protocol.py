import unittest

from tools.attribution.jetson import protocol


class ProtocolTest(unittest.TestCase):
    def test_matrix_pairs_fresh_processes_and_adjusts_start_order(self):
        plan = protocol.plan()
        self.assertEqual(len(plan), 132)
        self.assertEqual(plan[:4], [
            ("cuda", 1, "warm", 1, "python"), ("cuda", 1, "warm", 1, "rust"),
            ("cuda", 1, "warm", 2, "rust"), ("cuda", 1, "warm", 2, "python"),
        ])
        self.assertEqual(sum(row[2] == "cold" for row in plan), 80)
        self.assertEqual({row[1] for row in plan if row[2] == "sustain"}, {1})
        self.assertEqual(len(set(plan)), len(plan))

    def test_recomputes_totals_before_percentiles(self):
        observed = protocol.latencies([
            {"preprocess_ms": 1, "session_ms": 12, "postprocess_ms": 2},
            {"preprocess_ms": 9, "session_ms": 1, "postprocess_ms": 1},
            {"preprocess_ms": 8, "session_ms": 8, "postprocess_ms": 2},
        ])
        self.assertEqual(observed["end_to_end_ms"]["p50"], 15)
        self.assertAlmostEqual(observed["end_to_end_ms"]["p99"], 17.94)
