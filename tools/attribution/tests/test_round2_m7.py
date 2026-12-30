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

    def test_refuses_unowned_cold_file_before_fadvise(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from unittest.mock import patch
        with TemporaryDirectory() as tmp, patch.object(round2_m7.os, "geteuid", return_value=-1), \
                patch.object(round2_m7.os, "posix_fadvise") as advise:
            path = Path(tmp)/"model"
            path.write_bytes(b"x")
            with self.assertRaises(PermissionError):
                round2_m7.cache_state([path], "cold")
            advise.assert_not_called()

    def test_cache_verification_requires_all_four_nonempty_inputs(self):
        self.assertTrue(hasattr(round2_m7, "verified"))
        cold = {key: (0, 3) for key in ("model", "target", "reference", "mask")}
        self.assertTrue(round2_m7.verified(cold, "cold"))
        self.assertFalse(round2_m7.verified(cold, "warm"))
        self.assertFalse(round2_m7.verified(dict(cold, mask=(0, 0)), "cold"))
        self.assertFalse(round2_m7.verified(dict(cold, model=(1, 3)), "cold"))
        self.assertFalse(round2_m7.verified({}, "cold"))
