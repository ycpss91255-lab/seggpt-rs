import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest


class ReportTest(unittest.TestCase):
    def test_paired_metrics_retries_and_sensitivity(self):
        self.assertTrue((Path(__file__).parents[1] / "report.py").is_file())
        from tools.attribution.jetson import report
        with TemporaryDirectory() as tmp:
            group = Path(tmp)
            for i in (1, 2):
                (group / "raw/attempts" / f"cuda-n1-warm-1-python-flagged-{i}").mkdir(parents=True)
            runs = []
            for mode in ("warm", "cold"):
                for i in (1, 2):
                    for lang in ("rust", "python"):
                        value = 10 + (2*i if lang == "rust" else 0)
                        runs.append(dict(step=["cuda", 1, mode, i, lang], status="complete",
                                         host_check=dict(flagged=i == 2 and lang == "rust", other_users=["secret"]),
                                         idle_rss_kib=value*1024, peak_rss_kib=value*2048,
                                         latency_ms={"session_ms": {"p50": value}},
                                         power={"module_three_rail": dict(joules_per_inference=value),
                                                "VDD_CPU_CV": dict(joules_per_inference=value/2)}))
            (group / "summary.json").write_text(json.dumps(dict(runs=runs[::-1])))
            report.main([tmp])
            full = json.loads((group / "report.json").read_text())
            warm = full["cells"]["cuda-n1-warm"]
            self.assertEqual(warm["retries"], {"python": 2, "rust": 0})
            self.assertEqual(len(full["flagged"]), 2)
            diff = warm["energy_j"]["module_three_rail"]
            self.assertEqual(diff["mean"], 3)
            self.assertAlmostEqual(diff["ci95"][1], 15.706205)
            self.assertEqual(diff["percent_python"], 30)
            self.assertEqual(warm["energy_j"]["VDD_CPU_CV"]["mean"], 1.5)
            cold = full["cells"]["cuda-n1-cold"]
            self.assertNotIn("energy_j", cold)
            self.assertEqual(cold["rss_mib"]["peak"]["mean"], 6)
            report.main([tmp, "--exclude-flagged"])
            filtered = json.loads((group / "report-excluded.json").read_text())
            self.assertEqual(filtered["excluded_pairs"], ["cuda-n1-cold-2", "cuda-n1-warm-2"])
            cell = filtered["cells"]["cuda-n1-warm"]
            for key, metric in (("energy_j", "module_three_rail"), ("rss_mib", "idle"),
                                ("latency_ms", "session_ms.p50")):
                self.assertEqual(cell[key][metric]["mean"], 2)
                self.assertIsNone(cell[key][metric]["ci95"])
            md = (group / "report-excluded.md").read_text()
            self.assertIn("cuda-n1-cold-2", md)
            self.assertNotIn("secret", md + json.dumps(full))
