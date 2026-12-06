import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

import compare
from compare import aggregate, mask_metrics, preproc_difference


class CompareTest(unittest.TestCase):
    def scratch_directory(self):
        return tempfile.TemporaryDirectory()

    def test_scratch_directory_uses_configured_root(self):
        with tempfile.TemporaryDirectory() as root, patch.object(tempfile, "tempdir", root):
            with self.scratch_directory() as directory:
                self.assertEqual(Path(directory).parent, Path(root))

    def test_agreement_boundary_and_iou(self):
        base = np.ones((1, 1000), dtype=bool)
        observed = base.copy()
        observed[0, 0] = False
        self.assertEqual(
            mask_metrics(observed, base),
            {"agreement": .999, "agreement_pass": True, "iou_fp32": .999},
        )
        observed[0, 1] = False
        self.assertFalse(mask_metrics(observed, base)["agreement_pass"])
        self.assertEqual(mask_metrics(~base, ~base)["iou_fp32"], 1.0)

    def test_pooled_latency_reports_median_and_percentiles(self):
        row = {"agreement_pass": True, "agreement": 1.0, "iou_fp32": 1.0,
               "iou_gt": 1.0, "pred_max_abs": 0.0, "pred_mean_abs": 0.0}
        result = aggregate([
            {**row, "latency_ms": {"session_ms": [0, 20, 40]}},
            {**row, "latency_ms": {"session_ms": [10, 30, 50]}},
        ])
        self.assertEqual(
            {key: result.get(key, {}).get("session_ms") for key in ("p10_ms", "median_ms", "p90_ms")},
            {"p10_ms": 5.0, "median_ms": 25.0, "p90_ms": 45.0},
        )

    def test_standalone_fp32_golden_accepts_one_end_to_end_sample(self):
        with self.scratch_directory() as directory:
            root = Path(directory)
            case = root / "torch-fp32" / "sample"
            case.mkdir(parents=True)
            timing = {"end_to_end_ms": [1.5]}
            (case / "latency.json").write_text(json.dumps(timing))
            np.zeros((3, 448, 448), dtype="<f4").tofile(case / "pred.f32")
            with patch.object(compare, "ROUNDS", ()), patch.object(compare, "OUTPUT", root), \
                    patch.object(compare, "read_image", return_value=np.zeros((1, 1))):
                self.assertEqual(compare.load_result("torch-fp32", "sample")[2], timing)

    def test_interleaved_report_reads_first_round_accuracy_and_all_timings(self):
        with self.scratch_directory() as directory:
            root = Path(directory)
            rounds = tuple(root / f"round-{n}" for n in (1, 2, 3))
            for n, round_dir in enumerate(rounds, 1):
                case = round_dir / "torch-fp32" / "sample"
                case.mkdir(parents=True)
                (case / "latency.json").write_text(json.dumps({"end_to_end_ms": [n] * 10}))
                if n == 1:
                    np.zeros((3, 448, 448), dtype="<f4").tofile(case / "pred.f32")
            with patch.object(compare, "ROUNDS", rounds), patch.object(compare, "OUTPUT", root), \
                    patch.object(compare, "read_image", return_value=np.zeros((1, 1))) as read:
                result = compare.load_result("torch-fp32", "sample")
                self.assertIsNotNone(result, "交錯比較須讀取首輪產物")
                read.assert_called_once_with(rounds[0] / "torch-fp32/sample/mask.png")
                self.assertEqual(result[2]["end_to_end_ms"], [1] * 10 + [2] * 10 + [3] * 10)

    def test_cpu_acceptance_requires_results_for_every_case(self):
        with self.scratch_directory() as directory:
            root = Path(directory)
            (root / "cases.json").write_text(
                json.dumps([{"id": "hmbb", "gt": "gt.png", "refs": [{}]}])
            )
            mask = np.zeros((1, 1), dtype=bool)
            pred = np.zeros((3, 448, 448))
            with patch.object(compare, "DATA", root), patch.object(compare, "OUTPUT", root), \
                    patch.object(compare, "load_result", return_value=None) as load, \
                    patch.object(compare, "read_image", return_value=mask), \
                    patch.object(compare, "expected_preproc", return_value={}):
                golden = mask, pred, {"end_to_end_ms": [1] * 10}
                rust = mask, pred, {"session_ms": [2] * 10, "end_to_end_ms": [3] * 10}
                results = {"torch-fp32": golden, "rust-cuda": rust}
                load.side_effect = lambda variant, case: results.get(variant)
                with self.assertRaisesRegex(FileNotFoundError, "rust-cpu.*hmbb"):
                    compare.main(["--cpu"])
                results["rust-cpu"] = rust
                compare.main(["--cpu"])
            report = json.loads((root / "rust-cpu-compare/summary.json").read_text())
            self.assertEqual(set(report["groups"]["1"]), set(results))
            self.assertEqual(report["hmbb"]["rust-cpu"]["median_ms"]["session_ms"], 2)
            self.assertEqual(report["sweep"], {})

    def test_cpu_acceptance_can_select_one_case(self):
        with self.scratch_directory() as directory:
            root = Path(directory)
            (root / "cases.json").write_text(
                json.dumps([{"id": "bike-packing-n1"}, {"id": "hmbb"}])
            )
            row = {"n": 1, "variants": {}}
            with patch.object(compare, "DATA", root), patch.object(compare, "OUTPUT", root), \
                    patch.object(compare, "case_metrics", return_value=row) as metrics:
                compare.main(["--cpu", "--case", "bike-packing-n1"])
            self.assertEqual(metrics.call_count, 1)
            self.assertEqual(metrics.call_args.args[0]["id"], "bike-packing-n1")
            report = root / "rust-cpu-compare/bike-packing-n1/summary.json"
            self.assertEqual(set(json.loads(report.read_text())["cases"]), {"bike-packing-n1"})

    def test_cpu_acceptance_fails_below_agreement_threshold(self):
        with self.scratch_directory() as directory:
            root = Path(directory)
            (root / "cases.json").write_text(json.dumps([
                {"id": case_id, "gt": "gt.png", "refs": [{}]}
                for case_id in ("cpu-low", "cpu-lower", "at-threshold")
            ]))
            mask = np.ones((1, 1000), dtype=bool)
            pred = np.zeros((3, 448, 448))
            rust_timing = {"session_ms": [2] * 10, "end_to_end_ms": [3] * 10}

            def load(variant, case_id):
                if variant == "torch-fp32":
                    return mask, pred, {"end_to_end_ms": [1] * 10}
                observed = mask.copy()
                differences = {"cpu-low": 2, "cpu-lower": 3, "at-threshold": 1}
                count = differences[case_id] if variant == "rust-cpu" else 3
                observed[0, :count] = False
                return observed, pred, rust_timing

            with patch.object(compare, "DATA", root), patch.object(compare, "OUTPUT", root), \
                    patch.object(compare, "load_result", side_effect=load), \
                    patch.object(compare, "read_image", return_value=mask), \
                    patch.object(compare, "expected_preproc", return_value={}):
                with self.assertRaises(SystemExit) as failure:
                    compare.main(["--cpu"])
                self.assertIn("cpu-low", str(failure.exception))
                self.assertIn("0.998", str(failure.exception))
                self.assertIn("cpu-lower", str(failure.exception))
                self.assertIn("0.997", str(failure.exception))
                self.assertNotIn("at-threshold", str(failure.exception))
                compare.main(["--cpu", "--case", "at-threshold"])

            summary = root / "rust-cpu-compare"
            self.assertTrue((summary / "summary.md").is_file())
            report = json.loads((summary / "summary.json").read_text())
            self.assertEqual(report["groups"]["1"]["rust-cpu"]["agreement_pass_count"], 1)

    def test_rgb_differences_count_pixels(self):
        expected = np.zeros((1, 2, 3), dtype=np.uint8)
        observed = expected.copy()
        observed[0, 0] = [1, 2, 3]
        self.assertEqual(preproc_difference(observed, expected), 1)


if __name__ == "__main__":
    unittest.main()
