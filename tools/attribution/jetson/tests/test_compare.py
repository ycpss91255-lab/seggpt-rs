import json
from pathlib import Path
import tempfile
import unittest

from tools.attribution.jetson import compare


class CompareTest(unittest.TestCase):
    def test_welch(self):
        # 兩組各兩筆，均值變異數皆為 1，自由度 2。
        result = compare.welch([3, 5], [1, 3])
        self.assertEqual(result["mean"], 2)
        self.assertAlmostEqual(result["ci95"][0], 2 - 4.30265273 * 2**0.5, places=5)
        self.assertAlmostEqual(compare.t95(2.5), 3.574655, places=5)
        self.assertEqual(compare.welch([2, 2], [3, 3])["ci95"], [-1, -1])
        self.assertIsNone(compare.welch([2], [3, 4])["ci95"])

    def test_unequal_sizes(self):
        result = compare.welch([2, 4], [1, 2, 3])
        self.assertAlmostEqual(result["df"], 32 / 19)
        self.assertAlmostEqual(result["ci95"][1], 1 + compare.t95(32 / 19) * (4 / 3)**0.5)

    def test_stale_raw(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            raw = directory / "raw" / "cuda-n1-warm-1-python"
            raw.mkdir(parents=True)
            step = ["cuda", 1, "warm", 1, "python"]
            (raw / "result.json").write_text(json.dumps(dict(step=step[:-1] + ["rust"], events=[])))
            with self.assertRaises(ValueError):
                compare.frequency(directory, "cuda-n1-warm", "python", {1: dict(step=step, inferences=0)})

    def test_reports(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for group in ("main", "a2-preallocated", "a2-postprocess-cached",
                          "cv2-one-thread", "pinned-cpu4-7", "iobinding"):
                directory = root / group
                directory.mkdir()
                runs = []
                for lang, values in (("python", [1, 3, 11]), ("rust", [6, 4])):
                    for pair, value in enumerate(values, 1):
                        step = ["cuda", 1, "warm", pair, lang]
                        if group == "main":
                            value -= 1 if lang == "python" else 3
                        runs.insert(0, dict(step=step, status="complete", inferences=3,
                                            latency_ms={key: {"p50": value + i} for i, key in enumerate(
                                                ("preprocess_ms", "session_ms", "postprocess_ms", "end_to_end_ms"))}))
                        raw = directory / "raw" / f"cuda-n1-warm-{pair}-{lang}"
                        raw.mkdir(parents=True)
                        events = [{"event": "ready"}] + [
                            dict(event="sample", pre_cpu_khz=f, post_cpu_khz=3000, preprocess_ms=v)
                            for f, v in [(1000, value), (2000, 10), (None, 7)]]
                        (raw / "result.json").write_text(json.dumps(dict(events=events)))
                runs.append(dict(step=["cuda", 1, "warm", 3, "rust"], status="failed"))
                runs.append(dict(runs[0], step=["tensorrt", 8, "cold", 1, "rust"]))
                runs.append(dict(step=["cuda", 1, "sustain", 1, "rust"], status="pending"))
                (directory / "summary.json").write_text(json.dumps(dict(runs=runs, host="/private/device")))
            compare.main([tmp])
            self.assertTrue((root / "compare.json").is_file())
            data = (root / "compare.json").read_text()
            md = (root / "compare.md").read_text()
            self.assertNotIn("/private", data + md)
            self.assertNotIn(tmp, data + md)
            self.assertIn("Welch", md)
            self.assertIn("非配對", md)
            report = json.loads(data)
            self.assertEqual(len(report["controls"]), 5)
            for name, cells in report["controls"].items():
                self.assertIn(name, md)
                self.assertEqual(set(cells), {"cuda-n1-warm", "tensorrt-n8-cold"})
                metrics = cells["cuda-n1-warm"]
                self.assertEqual(len(metrics), 4)
                for item in metrics.values():
                    paired = item["paired_rust_minus_python"]
                    self.assertEqual(paired["count"], 2)
                    self.assertEqual(paired["mean"], 3)
                    self.assertAlmostEqual(paired["ci95"][1], 3 + 2 * 12.706205)
                    changes = item["welch_control_minus_main"]
                    self.assertEqual(changes["python"]["mean"], 1)
                    self.assertEqual(changes["rust"]["mean"], 3)
            bins = report["frequency"]["iobinding"]["cuda-n1-warm"]
            self.assertEqual(bins["python"]["bins"][0], dict(khz=1000, count=3, p50_ms=3))
            self.assertEqual(bins["rust"]["bins"][0], dict(khz=1000, count=2, p50_ms=5))
            self.assertEqual(bins["rust"]["missing_khz"], 2)
            self.assertEqual(bins["rust"].get("post_bins"), [dict(khz=3000, count=6)])
            self.assertEqual(bins["python"]["missing_post_khz"], 0)
            self.assertIn("post_cpu_khz", md)
            self.assertEqual(report["frequency"]["main"]["tensorrt-n8-cold"]["rust"]["missing_samples"], 3)

    def test_prewarm_uses_reference(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for group, ms in (("main-ref", 2), ("prewarm", 5)):
                (root / group).mkdir()
                row = dict(status="complete", step=["cuda", 1, "cold", 1, "python"],
                           inferences=1, latency_ms={key: {"p50": ms} for key in compare.METRICS})
                (root / group / "summary.json").write_text(json.dumps(dict(runs=[row])))
            self.assertTrue(hasattr(compare, "BASELINES"))
            compare.main([tmp, "--control", "prewarm"])
            report = json.loads((root / "compare.json").read_text())
            self.assertEqual(report["baselines"], {"prewarm": "main-ref"})
            data = report["controls"]["prewarm"]["cuda-n1-cold"]["session_ms"]
            self.assertEqual(data["welch_control_minus_reference"]["python"]["mean"], 3)
            self.assertIn("main-ref", (root / "compare.md").read_text())
