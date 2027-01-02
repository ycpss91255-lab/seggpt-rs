import unittest

from tools.attribution.jetson import protocol


class ProtocolTest(unittest.TestCase):
    def test_matrix_pairs_fresh_processes_and_adjusts_start_order(self):
        plan = protocol.plan()
        # 暖機 4 對、冷啟動 6 對：先後順序各半（審查 m4）。
        self.assertEqual(len(plan), 2 * 4 * (4 * 2 + 6 * 2) + 4)
        for mode, pairs in (("warm", 4), ("cold", 6)):
            firsts = [row[4] for row in plan if row[2] == mode and row[:2] == ("cuda", 1)][::2]
            self.assertEqual(len(firsts), pairs)
            self.assertEqual(firsts.count("python"), pairs // 2)
        self.assertEqual(plan[:4], [
            ("cuda", 1, "warm", 1, "python"), ("cuda", 1, "warm", 1, "rust"),
            ("cuda", 1, "warm", 2, "rust"), ("cuda", 1, "warm", 2, "python"),
        ])
        self.assertEqual(sum(row[2] == "cold" for row in plan), 96)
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

    def test_custom_pairs_balance_every_group(self):
        import inspect
        self.assertIn("warm_pairs", inspect.signature(protocol.plan).parameters)
        for count in (6, 8, 10):
            steps = protocol.plan(count, 8)
            for ep in ("cuda", "tensorrt"):
                for n in (1, 2, 4, 8):
                    for mode, pairs in (("warm", count), ("cold", 8)):
                        rows = [s[4] for s in steps if s[:3] == (ep, n, mode)]
                        self.assertEqual(rows, ["python", "rust", "rust", "python"] * (pairs // 2))
        for counts in ((5, 6), (6, 7), (0, 6), (6, -2)):
            with self.assertRaises(ValueError):
                protocol.plan(*counts)
