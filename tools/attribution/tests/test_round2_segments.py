import unittest

from tools.attribution import round2_segments


class SegmentPlanTest(unittest.TestCase):
    def test_plan_contains_three_interleaved_procedure_pairs_per_setting(self):
        plan = round2_segments.plan()
        self.assertEqual(len(plan), 72)
        first_settings = [(plan[offset][1].ep, plan[offset][1].n) for offset in (0, 24, 48)]
        self.assertEqual(len(set(first_settings)), 3)
        first_languages = {}
        for (repeat, first), (second_repeat, second) in zip(plan[::2], plan[1::2]):
            self.assertEqual(repeat, second_repeat)
            self.assertEqual((first.ep, first.n), (second.ep, second.n))
            self.assertEqual({first.language, second.language}, {"python", "rust"})
            first_languages.setdefault((first.ep, first.n), []).append(first.language)
        self.assertEqual(
            set(first_languages),
            {(ep, n) for ep in ("cuda-tf32", "tensorrt-context", "cuda") for n in (1, 2, 4, 8)},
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
        self.assertEqual(len(report), 12)
        self.assertEqual(report[0]["metrics"]["preprocess_ms/p50_ms"], {
            "python_rust_ms": [(11, 10), (12, 10), (13, 10)],
            "rust_minus_python_ms": (-2, -3, -1),
        })

    def test_orphan_restarts_whole_pair_under_lock(self):
        self.assertTrue(hasattr(round2_segments, "run_pair"))
        import json
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from unittest.mock import patch
        from tools.attribution import desktop
        from datetime import datetime

        now = datetime(2026, 12, 31, 4, tzinfo=desktop.TAIPEI)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            steps = [step for _, step in round2_segments.plan()[2:4]]
            paths = [root / "r1" / step.name for step in steps]
            paths[0].mkdir(parents=True)
            args = SimpleNamespace(output=root, data=root, models=root, contexts=root, rust_binary=root)
            stats = {k: desktop.latency([1]*100) for k in
                     ("preprocess_ms", "postprocess_ms", "end_to_end_ms", "session_ms")}

            def save(path, offset):
                window = {"start_unix_seconds": now.timestamp()+offset,
                          "end_unix_seconds": now.timestamp()+offset+20, "inferences": 100}
                (path/"result.json").write_text(json.dumps({
                    "warmup": 5, "inference_window": window, "statistics": stats}))

            save(paths[0], -300)

            def execute(step, command, path, **kwargs):
                with desktop.desktop_lock(nonblocking=True) as locked:
                    self.assertFalse(locked)
                path.mkdir()
                save(path, paths.index(path)*90)

            with patch.object(desktop, "LOCK", root/"lock"), patch.object(desktop, "clock", return_value=now), \
                    patch.object(desktop, "wait_for_host") as gate, patch.object(desktop, "execute", side_effect=execute) as run:
                round2_segments.run_pair(args, 1, steps)
                round2_segments.run_pair(args, 1, steps)
                self.assertEqual(gate.call_count, 2)
                self.assertEqual(run.call_count, 2)
                self.assertEqual(len(list((root/"r1/attempts").glob("*/*/result.json"))), 1)
                self.assertEqual([c.kwargs["qualified_budget"] for c in run.call_args_list], [258, 129])

    def test_second_gate_expiry_archives_both_and_sleeps_unlocked(self):
        from datetime import datetime
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace
        from unittest.mock import patch
        from tools.attribution import desktop
        now = datetime(2026, 12, 31, 21, 50, tzinfo=desktop.TAIPEI)
        self.assertEqual(round2_segments.PAIR_SECONDS, {1: 238, 2: 258, 4: 304, 8: 418})

        def execute(step, command, path, **kwargs):
            path.mkdir()

        def gate(*args, **kwargs):
            nonlocal now
            if (root/"r1").exists():
                now = now.replace(hour=22)

        def sleep(seconds):
            with desktop.desktop_lock(nonblocking=True) as acquired:
                self.assertTrue(acquired)
            raise InterruptedError

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            args = SimpleNamespace(output=root, data=root, models=root, contexts=root, rust_binary=root)
            steps = [step for _, step in round2_segments.plan()[:2]]
            with patch.object(desktop, "LOCK", root/"lock"), patch.object(desktop, "clock", side_effect=lambda: now), \
                    patch.object(desktop, "wait_for_host", gate), patch.object(desktop, "sleep", sleep), \
                    patch.object(desktop, "execute", side_effect=execute) as run, self.assertRaises(InterruptedError):
                round2_segments.run_pair(args, 1, steps)
            self.assertEqual(run.call_count, 1)
            archived, = (root/"r1/attempts").iterdir()
            self.assertTrue((archived/steps[0].name).is_dir())
            self.assertTrue((archived/"retry.json").is_file())
