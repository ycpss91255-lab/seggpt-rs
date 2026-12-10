import unittest
from tools.attribution import round2_m7


class ColdStartTest(unittest.TestCase):
    def test_each_cache_state_has_ten_new_process_pairs(self):
        for state in ("warm", "cold"):
            ordered = round2_m7.plan(state)
            self.assertEqual(len(ordered), 20)
            self.assertEqual([step.language for step in ordered[:4]],
                             ["python", "rust", "rust", "python"])
            self.assertEqual(len({step.name for step in ordered}), 20)

    def test_setup_trims_before_decoding(self):
        events = []
        result = round2_m7.prepare(lambda: events.append("session") or "session",
                                   lambda: events.append("trim"),
                                   lambda: events.append("decode") or "images")
        self.assertEqual(events, ["session", "trim", "decode"])
        self.assertEqual(result, ("session", "images"))
