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

    def test_startup_marks_are_ordered_and_complete(self):
        self.assertTrue(hasattr(round2_m7, "startup_marks"))
        stages = ("imports_done", "session_done", "decode_start", "decode_done", "infer_start", "first_done")
        lines = ["ORT log"] + [f"M7 {name} {i}.0" for i, name in enumerate(stages, 2)]
        actual = round2_m7.startup_marks(1.0, lines)
        self.assertEqual(actual, dict(zip(("process_start", *stages), range(1, 8))))
        for broken in (lines[:-1], lines + lines[-1:], lines[:2] + lines[3:],
                       lines[:-1] + ["M7 first_done nan"], lines[:-1] + ["M7 first_done 3"],
                       lines[:1] + [lines[2], lines[1]] + lines[3:]):
            with self.subTest(broken=broken), self.assertRaises(ValueError):
                round2_m7.startup_marks(1.0, broken)

    def test_python_marks_bracket_trim_decode_and_prediction(self):
        from unittest.mock import patch
        from tools.attribution import memory
        import io

        events = []
        def record(stage):
            events.append(stage)

        self.assertTrue(hasattr(round2_m7, "measure_python"))
        with patch.object(memory, "trim_glibc", lambda: record("trim")), \
                patch("sys.stdin", io.StringIO("RUN\nEXIT\n")), patch("sys.stdout", io.StringIO()):
            round2_m7.measure_python(lambda: record("create") or 1, lambda: record("load") or 2,
                                     lambda session, images: record((session, images)), record)
        self.assertEqual(events, ["create", "session_done", "trim", "decode_start", "load",
                                  "decode_done", "infer_start", (1, 2), "first_done"])

    def test_rust_worker_marks_match_python_boundaries(self):
        from pathlib import Path

        source = (Path(__file__).resolve().parents[3] / "rust/seggpt_rs/src/main.rs").read_text()
        self.assertIn("self.measure && iteration == warmup", source, "first_done 未限制在暖機後第一筆")
        for function, markers in (
            ("main", ['m7_mark("imports_done")', "create_session(", 'm7_mark("decode_start")',
                      "Case::load(", 'm7_mark("decode_done")', "run_case("]),
            ("create_session", [".commit_from_file(", 'm7_mark("session_done")', "memory.after_load()"]),
            ("run_case", ['checkpoint("IDLE", "RUN")', 'm7_mark("infer_start")', "Prepared::new(",
                          "postprocess(", "if benchmark.first_measured(iteration, warmup)", 'm7_mark("first_done")', 'checkpoint("DONE", "EXIT")']),
        ):
            body = source.split(f"fn {function}(", 1)[1].split("\n}", 1)[0]
            for marker in markers:
                self.assertIn(marker, body, marker)
                body = body.split(marker, 1)[1]
