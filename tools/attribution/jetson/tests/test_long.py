import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools.attribution.jetson import protocol, runner, summary, worker


class LongRunTest(unittest.TestCase):
    def test_long_is_opt_in_and_balances_every_pair(self):
        self.assertFalse(any(step[2] == "long" for step in protocol.plan()))
        with TemporaryDirectory() as root, patch("sys.stdout", io.StringIO()), \
                patch.object(runner, "run_step", return_value="complete") as run:
            argv = ["runner", root, root, "rust", "--mode", "long", "--ep", "cuda", "--n", "2",
                    "--long-pairs", "4"]
            with patch("sys.argv", argv):
                try:
                    runner.main()
                except SystemExit as error:
                    self.fail(f"長測參數解析失敗 {error}")
            steps = [call.args[0] for call in run.call_args_list]
            self.assertEqual([step[4] for step in steps], ["python", "rust", "rust", "python"] * 2)
            self.assertTrue(all(step[:3] == ("cuda", 2, "long") for step in steps))

    def test_long_keeps_1000_after_five_warmups(self):
        calls = iter(range(1006))
        rows = []
        try:
            worker.measure("long", lambda: next(calls), rows.append)
        except KeyError:
            self.fail("缺少 long 筆數")
        self.assertEqual(rows, list(range(5, 1005)))
        self.assertIn('"long" => Some((5, 1000, 0))', Path(worker.__file__).with_name("counts.rs").read_text())

    def test_long_rejects_short_and_interrupted_attempts(self):
        def complete(n, code):
            events = [{"event": "ready"}, {"event": "begin"}] + [{"event": "sample"}] * n + [{"event": "done"}]
            return runner.complete("long", code, events)
        try:
            self.assertFalse(complete(999, 0))
            self.assertTrue(complete(1000, 0))
            self.assertFalse(complete(1000, 1))
        except KeyError:
            self.fail("缺少長測完成條件")

    def test_long_summary_reads_configured_pairs(self):
        with TemporaryDirectory() as tmp, patch("builtins.print") as output:
            raw = Path(tmp) / "raw"
            raw.mkdir()
            (raw.parent / "inputs.txt").write_text("runner --mode long --long-pairs 4\n")
            with patch("sys.argv", ["summary", str(raw)]):
                summary.main()
            rows = json.loads(output.call_args.args[0])["runs"]
            self.assertEqual(len(rows), 64)
            self.assertEqual({r["step"][2] for r in rows}, {"long"})

    def test_gc_callback_records_generations_and_restores_previous_list(self):
        import gc
        before = gc.callbacks.copy()
        calls = 0
        def infer():
            nonlocal calls
            calls += 1
            if calls == 6:
                gc.collect(0)
                gc.collect(1)
            return calls

        events = worker.measure("long", infer, lambda _: None)
        self.assertIsInstance(events, list)
        self.assertTrue({0, 1}.issubset({e["generation"] for e in events}))
        self.assertTrue(all(0 < e["start_s"] <= e["end_s"] for e in events))
        self.assertEqual(gc.callbacks, before)

    def test_gc_excludes_warmup_and_cleans_up_on_failure(self):
        import gc
        before = gc.callbacks.copy()
        seen = []
        def infer():
            seen.append(len(gc.callbacks) - len(before))
            if len(seen) == 6:
                raise RuntimeError("failed inference")
        with self.assertRaisesRegex(RuntimeError, "failed inference"):
            worker.measure("long", infer, lambda _: None)
        self.assertEqual(gc.callbacks, before)
        self.assertEqual(seen, [0] * 5 + [1])
        worker.measure("cold", lambda: seen.append(len(gc.callbacks) - len(before)), lambda _: None)
        self.assertEqual(seen[-1], 0)

    def test_gc_windows_use_same_phase_boundaries_as_latency(self):
        self.assertTrue(hasattr(worker, "inference_windows"))
        self.assertEqual(worker.inference_windows([1, 4, 6, 7], 3), [[1, 3], [4, 7]])
        text = Path(worker.__file__).read_text()
        self.assertIn('row["inference_windows_s"] = inference_windows(times, prepared)', text)
        self.assertIn('gc_events', text)
