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

    def test_import_variants_match_pairs_and_isolate_results(self):
        self.assertTrue(hasattr(round2_m7, "runs"))
        for cache in ("warm", "cold"):
            rows = list(round2_m7.runs(cache))
            self.assertEqual(len(rows), 40)
            for variant in ("standard", "minimal"):
                self.assertEqual([step for group, step in rows if group == variant],
                                 round2_m7.plan(cache))
            self.assertEqual(len({(group, step.name) for group, step in rows}), 40)
            self.assertEqual([group for group, _ in rows[:8:2]],
                             ["standard", "minimal", "minimal", "standard"])

    def test_minimal_worker_has_no_project_imports(self):
        import ast
        from pathlib import Path

        script = Path(round2_m7.worker_args("minimal")[0]).name
        self.assertEqual(script, "round2_m7_minimal.py")
        tree = ast.parse(Path(round2_m7.__file__).with_name(script).read_text())
        modules = {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import)
                   for alias in node.names}
        modules.update(node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom))
        self.assertEqual(modules - {"ctypes", "json", "sys", "time"}, {"cv2", "numpy", "onnxruntime"})

    def test_minimal_session_matches_standard(self):
        from pathlib import Path
        from unittest.mock import MagicMock
        from tools.attribution import inference

        self.assertEqual(round2_m7.worker_args("minimal")[0], "/round2_m7_minimal.py")
        from tools.attribution import round2_m7_minimal as minimal
        ort = MagicMock()
        path, providers = inference.session_config(Path("/models"), 1, "cuda")
        session = ort.InferenceSession.return_value
        session.get_providers.return_value = [providers[0][0]]
        self.assertIs(minimal.create_session(ort), session)
        options = ort.SessionOptions.return_value
        options.add_session_config_entry.assert_called_once_with("session.disable_cpu_ep_fallback", "1")
        ort.InferenceSession.assert_called_once_with(str(path), sess_options=options, providers=providers)
        session.disable_fallback.assert_called_once_with()

    def test_minimal_mask_matches_standard(self):
        import os
        from unittest.mock import patch
        self.assertEqual(round2_m7.worker_args("minimal")[0], "/round2_m7_minimal.py")
        try:
            import numpy as np
            import cv2
        except ImportError:
            self.skipTest("需要 numpy 與 cv2")
        from tools.attribution import inference, round2_m7_minimal as minimal
        with patch.dict(os.environ, {"SEGGPT_WORKSPACE": os.getcwd()}):
            from tools.onnx_export import common

        class Session:
            def run(self, outputs, feeds):
                self.feeds = feeds
                return [feeds["images"][:, :, 448:, :]]

        rng = np.random.default_rng(31)
        standard, lean = Session(), Session()
        for height, width in ((47, 83), (480, 854)):
            target = rng.integers(256, size=(height, width, 3), dtype=np.uint8)
            ref = rng.integers(256, size=(63, 51, 3), dtype=np.uint8)
            mask = rng.integers(2, size=(63, 51), dtype=np.uint8)
            expected, _, _ = inference.predict(common, standard, (target, [ref], [mask]))
            actual = minimal.predict(lean, target, ref, mask, np, cv2)
            for key in ("images", "masks"):
                np.testing.assert_array_equal(lean.feeds[key], standard.feeds[key])
            np.testing.assert_array_equal(actual, expected)

    def test_import_profile_is_separate_from_timed_command(self):
        self.assertTrue(hasattr(round2_m7, "profile_command"))
        for variant in ("standard", "minimal"):
            cmd = ["docker", "run", "python3", *round2_m7.worker_args(variant)]
            profile = round2_m7.profile_command(cmd)
            self.assertEqual(profile, ["docker", "run", "python3", "-X", "importtime",
                                       *round2_m7.worker_args(variant), "--imports-only"])
            self.assertNotIn("-X", cmd)
            self.assertNotIn("--imports-only", cmd)

    def test_import_summary_ranks_top_ten_by_self_time(self):
        self.assertTrue(hasattr(round2_m7, "top_imports"))
        lines = ["import time: self [us] | cumulative | imported package", "other log"]
        lines += [f"import time: {i} | {100-i} |   module{i}" for i in range(14)]
        top = round2_m7.top_imports(lines)
        self.assertEqual(len(top), 10)
        self.assertEqual(top[0], {"module": "module13", "self_us": 13, "cumulative_us": 87})
        self.assertEqual(top[-1]["module"], "module4")
        with self.assertRaises(ValueError):
            round2_m7.top_imports(["no evidence"])

    def test_primary_startup_excludes_decode_and_sampler_pause(self):
        self.assertTrue(hasattr(round2_m7, "durations"))
        marks = dict(zip(round2_m7.STAGES, [10, 12, 16, 17, 20, 27, 32]))
        actual = round2_m7.durations(marks)
        self.assertEqual(actual, {"imports": 2, "session_setup": 4, "trim": 1,
                                  "decode": 3, "sampler_pause": 7, "first_inference": 5,
                                  "including_decode": 15, "excluding_decode": 12})
        changed = dict(marks, decode_done=25, infer_start=35, first_done=40)
        self.assertEqual(round2_m7.durations(changed)["excluding_decode"], 12)

    def test_input_files_reject_external_paths_and_symlinks(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        self.assertTrue(hasattr(round2_m7, "input_files"))
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / "testset"
            data.mkdir()
            (data / "link").symlink_to(root / "other")
            case = {"target": "target", "refs": [{"image": "ref", "mask": "mask"}]}
            self.assertEqual(round2_m7.input_files(root, data, case),
                             [root / "seggpt_n1.onnx", data / "target", data / "ref", data / "mask"])
            for name in ("../other", "link", str(root / "other")):
                with self.subTest(name=name), self.assertRaises(ValueError):
                    round2_m7.input_files(root, data, dict(case, target=name))

    def test_cold_advises_only_after_checking_every_owner(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch

        with TemporaryDirectory() as tmp, patch.object(round2_m7.os, "posix_fadvise") as advise:
            paths = [Path(tmp) / key for key in round2_m7.INPUTS]
            for path in paths:
                path.write_bytes(b"x")
            from types import SimpleNamespace
            uid = 1001
            owned = SimpleNamespace(st_mode=paths[0].stat().st_mode, st_uid=uid)
            other = SimpleNamespace(st_mode=owned.st_mode, st_uid=1002)
            with patch.object(round2_m7.os, "geteuid", return_value=uid), \
                    patch.object(round2_m7.os, "fstat", side_effect=[owned, other]):
                with self.assertRaises(PermissionError):
                    round2_m7.cache_state(paths, "cold")
            advise.assert_not_called()
            with patch.object(round2_m7.os, "geteuid", return_value=uid), \
                    patch.object(round2_m7.os, "fstat", return_value=owned), \
                    patch.object(round2_m7, "residency", return_value=(0, 1)) as check:
                state = round2_m7.cache_state(paths, "cold")
            self.assertTrue(round2_m7.verified(state, "cold"))
            self.assertEqual(check.call_count, 4)
            self.assertEqual(advise.call_count, 4)
            for call in advise.call_args_list:
                self.assertEqual(call.args[1:], (0, 0, round2_m7.os.POSIX_FADV_DONTNEED))

    def test_resume_requires_verified_cache_and_matching_timing(self):
        self.assertTrue(hasattr(round2_m7, "reusable"))
        marks = dict(zip(round2_m7.STAGES, range(1, 8)))
        result = dict(first_inference_seconds=1, inference_seconds=1, idle_rss_bytes=1,
                      inference_peak_rss_bytes=1, import_variant="standard",
                      file_cache_residency={key: [0, 1] for key in round2_m7.INPUTS},
                      startup_monotonic_seconds=marks, startup_seconds=round2_m7.durations(marks))
        self.assertTrue(round2_m7.reusable(result, "cold", "standard"))
        self.assertFalse(round2_m7.reusable(result, "warm", "standard"))
        self.assertFalse(round2_m7.reusable(result, "cold", "minimal"))
        for key in result:
            partial = result.copy()
            del partial[key]
            self.assertFalse(round2_m7.reusable(partial, "cold", "standard"), key)
        for bad in ([1, 4], None, [0, 0], [0, 1, 2]):
            result["file_cache_residency"]["mask"] = bad
            self.assertFalse(round2_m7.reusable(result, "cold", "standard"))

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

    def test_mask_evidence_requires_equal_shape_and_pixels(self):
        self.assertTrue(hasattr(round2_m7, "verify_masks"))
        from pathlib import Path
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            standard, minimal = root / "standard", root / "minimal"
            standard.write_bytes(b"1 2\n\x00\x01")
            for bad in (b"", b"2 1\n\x00\x01", b"1 2\n\x00\x00"):
                minimal.write_bytes(bad)
                with self.assertRaises(ValueError):
                    round2_m7.verify_masks(standard, minimal)
            minimal.write_bytes(standard.read_bytes())
            round2_m7.verify_masks(standard, minimal)

    def test_profiles_both_workers_and_writes_summary(self):
        from pathlib import Path
        from types import SimpleNamespace
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from tools.attribution import desktop
        import json

        def profile(cmd, **kwargs):
            self.assertIn("--imports-only", cmd)
            self.assertIn("importtime", cmd)
            self.assertIn("python3", cmd)
            kwargs["stderr"].write("import time: 8 | 9 | cv2\n")

        with TemporaryDirectory() as tmp, patch.object(desktop, "HOST", "jetson"), \
                patch.object(desktop, "run_container", side_effect=profile) as run:
            root = Path(tmp)
            args = SimpleNamespace(output=root, models=root, data=root, rust_binary=root / "rust")
            round2_m7.profile_imports(args)
            self.assertEqual(run.call_count, 2)
            summary = json.loads((root / "summary.json").read_text())["top_imports_by_self_us"]
            for variant in ("standard", "minimal"):
                self.assertTrue((root / "importtime" / variant / "importtime.log").is_file())
                self.assertEqual(summary[variant][0]["module"], "cv2")
