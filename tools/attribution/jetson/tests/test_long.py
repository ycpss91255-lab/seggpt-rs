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

    @staticmethod
    def result(language="python", count=1000, collections=()):
        samples = []
        for i in range(count):
            start = i * 10
            sample = {"event": "sample", "time": start + 7,
                      "preprocess_ms": 1, "session_ms": i, "postprocess_ms": 2}
            if language == "python":
                sample["inference_windows_s"] = [[start, start + 2], [start + 3, start + 7]]
            samples.append(sample)
        done = {"event": "done", "time": count * 10}
        if language == "python":
            done["gc_events"] = [{"generation": gen, "start_s": lo, "end_s": hi}
                                 for gen, lo, hi in collections]
        return {"status": "complete", "started": -1, "step": ("cuda", 1, "long", 1, language),
                "events": [{"event": "ready", "time": -1}, {"event": "begin", "time": 0},
                           *samples, done]}

    def test_long_percentiles_use_individual_samples_and_pair_deltas(self):
        runs = {}
        for language in ("python", "rust"):
            result = self.result(language)
            row = summary.summarize(result, [])
            runs[result["step"]] = row
            latency = row["latency_ms"]["end_to_end_ms"]
            self.assertIn("p99.9", latency)
            self.assertAlmostEqual(latency["p99"], 992.01)
            self.assertAlmostEqual(latency["p99.9"], 1001.001)
            if language == "rust":
                self.assertNotIn("gc", row)
            else:
                self.assertEqual(row["gc"]["overlap_samples"], 0)
        paired = summary.paired(runs)["cuda-n1-long"]
        self.assertEqual(paired["end_to_end_ms.p99.9"]["mean"], 0)

    def test_gc_deduplicates_samples_and_excludes_gap_and_exact_boundaries(self):
        result = self.result(collections=[(0, 0.5, 1), (1, 1, 1.5), (2, 6, 11),
                                          (0, 22, 23), (1, 27, 30)])
        row = summary.summarize(result, [])
        self.assertIn("gc", row)
        self.assertEqual(row["gc"]["events"], 5)
        self.assertEqual(row["gc"]["overlap_samples"], 2)
        self.assertEqual(row["gc"]["overlap_by_generation"], {"0": 1, "1": 1, "2": 2})

    def test_long_summary_rejects_partial_and_missing_gc_evidence(self):
        partial = self.result(count=999)
        missing = self.result()
        del missing["events"][-1]["gc_events"]
        missing_windows = self.result()
        del missing_windows["events"][2]["inference_windows_s"]
        for result in (partial, missing, missing_windows):
            self.assertEqual(summary.summarize(result, [])["status"], "failed")

    def test_long_resume_rejects_invalid_evidence(self):
        self.assertTrue(hasattr(runner, "long_complete"))
        result = self.result(collections=[(0, 1, 2)])
        self.assertTrue(runner.long_complete(result))
        result["events"][-1]["gc_events"][0]["end_s"] = 0
        self.assertFalse(runner.long_complete(result))
        self.assertFalse(runner.long_complete(self.result(count=999)))
        self.assertTrue(runner.long_complete(self.result(language="rust")))

    def test_queue_long_only_n1_two_pairs_and_resume(self):
        jp7 = Path(runner.__file__).parent / "jp7"
        queue = (jp7 / "queue.sh").read_text()
        self.assertIn('run long "cuda:1 tensorrt:1" "" --mode long --long-pairs 2', queue)
        self.assertIn('MATRIX_DONE ${args[*]}', queue)
        self.assertIn('echo "groups $groups"', (jp7 / "matrix.sh").read_text())

    def test_long_summary_limits_pending_to_scheduled_groups(self):
        with TemporaryDirectory() as tmp, patch("builtins.print") as output:
            raw = Path(tmp) / "raw"
            raw.mkdir()
            (raw.parent / "inputs.txt").write_text("groups cuda:1 tensorrt:1\nrunner --mode long --long-pairs 2\n")
            with patch("sys.argv", ["summary", str(raw)]):
                summary.main()
            steps = [row["step"] for row in json.loads(output.call_args.args[0])["runs"]]
            self.assertEqual(len(steps), 8)
            self.assertEqual({tuple(s[:3]) for s in steps}, {("cuda", 1, "long"), ("tensorrt", 1, "long")})
            self.assertEqual([s[4] for s in steps], ["python", "rust", "rust", "python"] * 2)
