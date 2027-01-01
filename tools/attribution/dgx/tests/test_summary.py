import unittest

from tools.attribution.dgx import summary


def process(offset, language="python", pair=1, mode="warm", **cell):
    events = [{"event": "ready", "time": 2.0, "VmRSS": 1000}, {"event": "begin", "time": 3.0}]
    for index in range(4):
        events.append({"event": "sample", "time": 4.0 + index, "preprocess_ms": 10 + offset,
                       "session_ms": 100 + index, "postprocess_ms": 1, "minor_faults": [5, 6, 7]})
    events += [{"event": "done", "time": 8.0, "VmHWM": 2000}]
    return {"status": "complete", "started": 1.0, "events": events, "cell": {
        "suite": "timing", "ep": "cuda", "n": 1, "mode": mode, "variant": "", "pair": pair,
        "language": language, **cell}}


GPU = [{"time": t / 5, "power_w": 50.0, "sm_mhz": 2400, "temperature_c": 60} for t in range(60)]


class SummaryTest(unittest.TestCase):
    def test_process_metrics_cover_phases_memory_startup_and_energy(self):
        row = summary.metrics(process(0), GPU, [], set())
        self.assertEqual(row["preprocess_ms.p50"], 10)
        self.assertEqual(row["session_ms.p50"], 101.5)
        self.assertEqual(row["end_to_end_ms.p50"], 112.5)
        self.assertEqual(row["outside_session_ms.p50"], 11)
        self.assertEqual((row["ready_ms"], row["idle_rss_kib"], row["peak_rss_kib"]), (1000, 1000, 2000))
        self.assertAlmostEqual(row["joules_per_inference"], 50 * 5 / 4)
        self.assertEqual(row["minor_faults.session"], 6)
        self.assertEqual(row["sm_mhz.median"], 2400)

    def test_cold_process_reports_first_inference_without_an_energy_claim(self):
        row = summary.metrics(process(0, mode="cold"), GPU, [], set())
        self.assertEqual(row["first_ms"], 111)
        self.assertEqual(row["startup_to_first_ms"], 3000)
        self.assertNotIn("joules_per_inference", row)

    def test_interval_uses_student_t_for_up_to_ten_pairs(self):
        result = summary.interval([1.0, 2.0, 3.0])
        self.assertEqual(result["mean"], 2)
        self.assertAlmostEqual(result["ci95"][0], 2 - 4.302653 / 3**0.5)
        self.assertAlmostEqual(summary.interval([0.0, 2.0] * 5)["ci95"][1],
                               1 + 2.262157 * (10 / 9)**0.5 / 10**0.5)
        self.assertIsNone(summary.interval([1.0])["ci95"])

    def test_pairs_are_matched_by_round_and_ignore_missing_partners(self):
        runs = [(process(0, pair=1)["cell"], {"x": 10}), (process(0, "rust", 1)["cell"], {"x": 7}),
                (process(0, pair=2)["cell"], {"x": 20}), (process(0, "rust", 2)["cell"], {"x": 15}),
                (process(0, pair=3)["cell"], {"x": 99})]
        result = summary.paired(runs)["timing/cuda/n1/warm"]["x"]
        self.assertEqual((result["python"], result["rust"]), ([10, 20], [7, 15]))
        self.assertEqual(result["difference"]["mean"], -4)
        self.assertAlmostEqual(result["percent"]["mean"], (-30 - 25) / 2)

    def test_stage_times_and_memory_are_split_between_load_steps(self):
        result = process(0, mode="cold")
        result["events"][:0] = [{"event": "stage", "name": "interpreter", "time": 1.2, "VmRSS": 10, "RssAnon": 4},
                                {"event": "stage", "name": "session", "time": 1.9, "VmRSS": 60, "RssAnon": 50}]
        row = summary.metrics(result, GPU, [], set())
        self.assertAlmostEqual(row.get("stage_ms.runtime", 0), 200)
        self.assertAlmostEqual(row["stage_ms.session"], 700)
        self.assertEqual((row["rss_kib.runtime"], row["anon_kib.session"]), (10, 50))

    def test_comparisons_pair_variants_within_the_same_round(self):
        def run(variant, pair, value):
            return process(0, variant=variant, pair=pair, suite="matrix")["cell"], {"x": value}

        runs = [run("baseline", 1, 10), run("optimized", 1, 6), run("rust", 1, 5),
                run("baseline", 2, 20), run("optimized", 2, 9), run("rust", 2, 9), run("rust", 3, 1)]
        report = summary.compare(runs)["matrix/cuda/n1"]
        self.assertEqual(report["rust-optimized"]["x"]["difference"]["mean"], -0.5)
        self.assertEqual(report["rust-baseline"]["x"]["reference"], [10, 20])
        self.assertEqual(report["optimized-baseline"]["x"]["candidate"], [6, 9])
        self.assertNotIn("pre-baseline", report)

    def test_http_comparisons_keep_loads_apart(self):
        runs = [({"suite": "http-workers", "ep": "cuda", "n": 1, "load": load, "pair": 1, "language": "python",
                  "variant": variant}, {"x": value})
                for load, variant, value in (("w2-closed", "baseline", 4), ("w2-closed", "optimized", 3),
                                             ("w4-closed", "baseline", 9), ("w4-closed", "optimized", 5))]
        report = summary.compare(runs)
        self.assertEqual(report["http-workers/cuda/n1/w4-closed"]["optimized-baseline"]["x"]["difference"]["mean"], -4)

    def test_ablation_splits_allocator_implementation_and_remaining_difference(self):
        values = {"baseline": 10, "allocator": 8, "preallocated": 7, "blob": 6,
                  "allocator-preallocated": 5, "allocator-blob": 4, "rust": 3}
        self.assertEqual(summary.decompose(values, "blob"), {
            "allocator_ms": 2, "implementation_ms": 4, "remaining_ms": 1, "total_ms": 7,
            "default_rewrite_ms": 4, "default_remaining_ms": 3})

    def test_sustained_drift_compares_the_first_and_last_windows(self):
        events = [{"event": "begin", "time": 0}]
        events += [{"event": "sample", "time": t, "preprocess_ms": 1, "session_ms": 100 + t / 10,
                    "postprocess_ms": 0} for t in range(1, 601)]
        events += [{"event": "done", "time": 600}]
        result = summary.drift({"events": events}, [{"time": t, "sm_mhz": 2000 - t, "temperature_c": 50}
                                                    for t in range(601)])
        self.assertAlmostEqual(result["first"]["end_to_end_ms.p50"], 107.05)
        self.assertAlmostEqual(result["last"]["end_to_end_ms.p50"], 155)
        self.assertEqual(result["last"]["sm_mhz.median"], 1460)

    def test_long_tail_counts_inferences_and_individual_collections(self):
        result = process(0, mode="long")
        samples = [dict(result["events"][2], preprocess_ms=i, gc=[]) for i in reversed(range(1000))]
        result["events"][2:-1] = samples
        samples[9]["gc"] = [[0, 1], [2, 3]]
        samples[10]["gc"] = [[1, 2]]
        row = summary.metrics(result, GPU, [], set())
        self.assertAlmostEqual(row.get("end_to_end_ms.p99.9", 0), 1099.001)
        self.assertEqual(row["end_to_end_ms.max"], 1100)
        self.assertEqual((row["gc.samples"], row["gc.ms_total"], row["gc.ms_max"], row["gc.slowest_1pct"]),
                         (2, 6, 3, 0.1))

    def test_long_tail_distinguishes_missing_gc_from_no_collections(self):
        result = process(0, "rust", mode="long")
        row = summary.metrics(result, GPU, [], set())
        self.assertEqual(row.get("end_to_end_ms.max"), 114)
        self.assertFalse(any(key.startswith("gc.") for key in row))
        for sample in summary.split(result)[0]:
            sample["gc"] = []
        row = summary.metrics(result, GPU, [], set())
        self.assertEqual(row["gc.ms_max"], 0)
        result["cell"]["mode"] = "warm"
        self.assertEqual(summary.metrics(result, GPU, [], set()), summary.metrics(process(0), GPU, [], set()))

    def test_parser_comparisons_use_only_matching_rounds(self):
        runs = [({"suite": "http-parser", "ep": "cuda", "n": 1, "load": "w1-open", "pair": pair,
                  "variant": variant}, {"x": value})
                for pair, variant, value in [(1, "optimized", 10), (1, "split", 6), (1, "rust", 5), (2, "split", 9)]]
        report = summary.compare(runs).get("http-parser/cuda/n1/w1-open", {})
        self.assertEqual({name: row["x"]["difference"]["mean"] for name, row in report.items()},
                         {"split-optimized": -4, "rust-split": -1, "rust-optimized": -5})

    def test_optimized_comparisons_also_keep_legacy_core_results(self):
        def comparisons(suite, variants):
            runs = [(process(0, variant=name, suite=suite)["cell"], {"x": i}) for i, name in enumerate(variants)]
            return summary.compare(runs)[f"{suite}/cuda/n1"]

        versions = ["baseline", "optimized", "rust", "rust-optimized"]
        for suite in ("matrix", "tail"):
            rows = comparisons(suite, versions + ["rust-pre", "rust-post"])
            self.assertIn("rust-optimized-optimized", rows)
            self.assertEqual(rows["rust-optimized-rust"]["x"]["difference"]["mean"], 1)
            if suite == "matrix":
                self.assertTrue({"rust-pre-rust", "rust-post-rust"} <= rows.keys())
        for rust in ("rust", "rust-optimized"):
            self.assertEqual(set(comparisons("core", ["optimized", "shared", rust])),
                             {"shared-optimized", f"{rust}-shared", f"{rust}-optimized"})

    def test_matrix_compares_single_thread_opencv(self):
        runs = [(process(0, suite="matrix", variant=v)["cell"], {"x": 1})
                for v in ("optimized", "optimized-cv1", "rust-optimized")]
        self.assertTrue({"optimized-cv1-optimized", "rust-optimized-optimized-cv1"}
                        <= summary.compare(runs)["matrix/cuda/n1"].keys())

    def test_runtime_load_trim_and_threads_leave_events_unchanged(self):
        result = process(0, "rust", mode="cold")
        result["events"][0]["cv_threads"] = 1
        result["events"][:0] = [{"event": "stage", "name": name, "time": t, "VmRSS": 1, "RssAnon": 1}
                                for name, t in (("process", 1.1), ("decode", 1.25), ("session", 1.75))]
        row = summary.metrics(result, GPU, [], set())
        self.assertIn("stage_ms.runtime", row)
        self.assertEqual(result["events"][0]["name"], "process")
        self.assertEqual((row["load_ms"], row["trim_ms"], row["cv_threads"]), (250, 250, 1))

    def test_startup_medians_use_complete_rounds_only(self):
        runs = [(process(0, suite="startup", variant=v, pair=p)["cell"], {"x": value})
                for p, v, value in [(1, "baseline", 10), (1, "lean", 4), (2, "baseline", 8), (2, "lean", 2),
                                    (3, "baseline", 40)]]
        rows = summary.compare(runs).get("startup/cuda/n1", {})
        self.assertIn("lean-baseline", rows)
        row = rows["lean-baseline"]["x"]
        self.assertEqual((row["reference_median"], row["candidate_median"]), (9, 3))

    def test_optional_diagnostics_keep_counts_and_first_decode_separate(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory

        self.assertTrue(hasattr(summary, "diagnostics"))
        with TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertEqual(summary.diagnostics(root), {})
            (root / "png.json").write_text(json.dumps([
                {"pair": 1, "language": language, "decode_ms": [first] + [2] * 30}
                for language, first in (("python", 8), ("rust", 10))]))
            (root / "memory.json").write_text(json.dumps([
                {"pair": 1, "ep": "cuda", "count": n, "n": 1, "variant": v, "total": {"pss_kib": n * x},
                 "workers": [{"pss_kib": x}] * n} for n in (1, 2) for v, x in (("baseline", 9), ("rust", 6))]))
            (root / "startup.json").write_text(json.dumps({"commands": {"isolated": [1, 3]}}))
            (root / "imports-lean").mkdir()
            (root / "imports-lean/importtime.log").write_text("import time:  7 | 10 |   numpy\n")
            report = summary.diagnostics(root)
        self.assertEqual(report["png"]["first_ms"]["difference"]["mean"], 2)
        self.assertEqual(report["png"]["repeat_ms"]["python_median"], 2)
        self.assertEqual(report["startup_ms"]["isolated"]["median"], 2)
        self.assertEqual(report["importtime_us"]["lean"]["numpy"]["self"], 7)
        self.assertEqual(report["memory"]["memory/cuda/n1/w2"]["rust-baseline"]["pss_kib"]["candidate_median"], 12)

    def test_http_cores_compares_placement_and_services_within_each_load(self):
        runs = [({"suite": "http-cores", "ep": "tensorrt", "n": 1, "load": load, "pair": 1,
                  "variant": variant}, {"p50": value * scale})
                for load, scale in (("w2-closed", 1), ("w2-open", 2))
                for variant, value in (("split-mixed", 20), ("split-big", 15), ("rust-mixed", 12), ("rust-big", 10))]
        report = summary.compare(runs)
        for load, scale in (("w2-closed", 1), ("w2-open", 2)):
            key = f"http-cores/tensorrt/n1/{load}"
            self.assertIn(key, report)
            self.assertEqual({name: row["p50"]["difference"]["mean"] for name, row in report[key].items()},
                             {"split-big-split-mixed": -5 * scale, "rust-big-rust-mixed": -2 * scale,
                              "rust-big-split-big": -5 * scale, "rust-mixed-split-mixed": -8 * scale})
