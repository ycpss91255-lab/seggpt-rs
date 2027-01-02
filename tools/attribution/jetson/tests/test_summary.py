import unittest

from tools.attribution.jetson import summary


class SummaryTest(unittest.TestCase):
    def test_interval_uses_independent_paired_differences(self):
        actual = summary.interval([1, 2, 3])
        self.assertEqual(actual["mean"], 2)
        self.assertAlmostEqual(actual["ci95"][0], -0.48413787, places=4)
        self.assertIsNone(summary.interval([3])["ci95"])

    def test_tegrastats_keeps_reported_input_rail_and_exact_timestamp(self):
        sample = summary.sensor({
            "time": 15.25,
            "tegrastats": "12-08-2026 10:00:00 VDD_IN 45000mW/44000mW VDD_GPU_SOC 12400mW/10000mW",
            "mem_available_kib": 512,
            "cooling": {},
        })
        self.assertEqual(sample["time"], 15.25)
        self.assertEqual(sample["power_w"], {"VDD_IN": 45.0, "VDD_GPU_SOC": 12.4})

    def test_aligns_host_telemetry_while_preserving_system_sample_times(self):
        local = [{"time": 1.1, "mem_available_kib": 512, "cooling": {}}]
        host = [{"time": 1.4, "tegrastats": "RAM 1/2MB VDD_IN 45000mW/44000mW"},
                {"time": 9.0, "tegrastats": "RAM 1/2MB VDD_IN 47000mW/44000mW"}]
        reading = summary.align_telemetry(local, host, 1.0, 2.0)
        self.assertEqual([row["time"] for row in reading], [1.1, 1.4])
        self.assertEqual(reading[1]["power_w"], {"VDD_IN": 45.0})

    def test_pooled_percentiles_and_process_intervals_have_separate_counts(self):
        def rows(values):
            return [{"preprocess_ms": value, "session_ms": 1, "postprocess_ms": 1}
                    for value in values]
        actual = summary.aggregate_warm([rows([1, 2, 30]), rows([3, 4, 5])])
        self.assertEqual(actual["samples"], 6)
        self.assertEqual(actual["processes"], 2)
        self.assertEqual(actual["pooled_ms"]["end_to_end_ms"]["p50"], 5.5)
        self.assertEqual(actual["process_intervals_ms"]["end_to_end_ms"]["p50"]["mean"], 5.0)

    def test_separates_locked_clock_snapshot_from_continuous_sampling(self):
        ack = ("cpu0: Online=1 MinFreq=2201600 MaxFreq=2201600 CurrentFreq=2201600\n"
               "GPU MinFreq=1300500000 MaxFreq=1300500000 CurrentFreq=1300500000\n"
               "EMC MinFreq=204000000 MaxFreq=3199000000 CurrentFreq=3199000000 FreqOverride=1\n")
        samples = [
            summary.sensor({"time": 1, "tegrastats": "CPU [1%@2201] GR3D_FREQ 99%"}),
            summary.sensor({"time": 2, "tegrastats": "GR3D_FREQ 80%@[1300,1300] EMC_FREQ 17%@3199"}),
        ]
        self.assertEqual(summary.clock_evidence(ack, samples), {
            "ack_current_mhz": {"cpu": 2201.6, "gpu": 1300.5, "emc": 3199.0},
            "tegrastats_samples": {"cpu": 1, "gpu": 1, "emc": 1},
            "tegrastats_total": 2,
        })

    def test_interval_supports_six_pairs(self):
        result = summary.interval([1.0, 2.0, 3.0, 4.0, 5.0, 6.0])
        self.assertEqual(result["count"], 6)
        self.assertAlmostEqual(result["ci95"][0], 3.5 - 2.570582 * 1.8708287 / 6 ** 0.5, places=5)

    def test_per_inference_cpu_and_emc_clocks_are_summarized(self):
        samples = [{"pre_cpu": 4, "pre_cpu_khz": 729600, "post_cpu_khz": 1344000, "pre_emc_hz": 3199000000},
                   {"pre_cpu": 5, "pre_cpu_khz": 1344000, "post_cpu_khz": 1344000, "pre_emc_hz": 3199000000},
                   {"pre_cpu": 5, "pre_cpu_khz": None, "post_cpu_khz": 2201600, "pre_emc_hz": 2133000000}]
        clocks = summary.inference_clocks(samples)
        self.assertEqual(clocks["pre_cpu_mhz"], {"p50": 1036.8, "min": 729.6, "max": 1344.0, "count": 2})
        self.assertEqual(clocks["post_cpu_mhz"]["p50"], 1344.0)
        self.assertEqual(clocks["emc_mhz"], {"p50": 3199.0, "min": 2133.0, "max": 3199.0, "count": 3})
        self.assertEqual(clocks["cores"], [4, 5])
        self.assertIsNone(summary.inference_clocks([{"preprocess_ms": 1}]))

    def test_extended_pair_intervals(self):
        from statistics import stdev
        from math import sqrt
        for n, critical in ((8, 2.364624), (10, 2.262157), (100, 1.984217)):
            try:
                result = summary.interval(range(n))
            except KeyError:
                self.fail(f"無法彙整 {n} 對")
            self.assertAlmostEqual((result["ci95"][1] - result["mean"]) * sqrt(n)
                                   / stdev(range(n)), critical, places=5)

    def test_summary_includes_extra_pairs_without_flags(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        with TemporaryDirectory() as raw, patch("sys.argv", ["summary", raw]), patch("builtins.print") as output:
            (Path(raw) / "cuda-n1-warm-8-rust").mkdir()
            summary.main()
            steps = [row["step"] for row in json.loads(output.call_args.args[0])["runs"]]
            self.assertIn(["cuda", 1, "warm", 8, "rust"], steps)

    def test_smaps_paired_differences_skip_missing_snapshots(self):
        runs = {}
        for pair in (1, 2):
            for language, value in (("python", 90), ("rust", 75)):
                step = ("cuda", 1, "cold", pair, language)
                row = {"status": "complete", "latency_ms": {}}
                if pair == 1 or language == "python":
                    row["smaps"] = {
                        phase: {"rss_kib": value, "anonymous_kib": value - 10, "file_kib": 10,
                                "gpu_kib": value // 3, "other_kib": 0,
                                "top_files_kib": {"lib.so": 5}, "gpu_mappings_kib": {"/dev/nvmap": 0}}
                        for phase in ("idle", "peak")}
                runs[step] = row
        diffs = summary.paired(runs)["cuda-n1-cold"]
        self.assertIn("smaps.idle.rss_kib", diffs)
        for phase in ("idle", "peak"):
            for metric, delta in (("rss_kib", -15), ("anonymous_kib", -15), ("file_kib", 0),
                                  ("gpu_kib", -5), ("other_kib", 0)):
                self.assertEqual(diffs[f"smaps.{phase}.{metric}"], {"count": 1, "mean": delta, "ci95": None})

    def test_smaps_preserves_mapping_detail_separately_from_high_water_mark(self):
        events = [{"event": "ready", "time": 1, "VmRSS": 200}, {"event": "begin", "time": 2},
                  {"event": "sample", "time": 3, "preprocess_ms": 1, "session_ms": 2, "postprocess_ms": 3},
                  {"event": "done", "time": 4, "VmHWM": 900}]
        detail = {"idle": {"rss_kib": 201}, "peak": {"rss_kib": 750, "gpu_mappings_kib": {"libcuda.so": 5}}}
        data = {"step": ("cuda", 1, "cold", 1, "rust"), "status": "complete", "started": 0,
                "events": events, "smaps": detail}
        row = summary.summarize(data, [])
        self.assertEqual(row.get("smaps"), detail)
        self.assertEqual(row["peak_rss_kib"], 900)

    def test_smaps_matrix_only_lists_requested_warm_pairs(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        with TemporaryDirectory() as tmp, patch("builtins.print") as output:
            raw = Path(tmp) / "raw"
            raw.mkdir()
            (raw.parent / "inputs.txt").write_text("runner --smaps --mode warm --warm-pairs 2\n")
            with patch("sys.argv", ["summary", str(raw)]):
                summary.main()
            steps = [row["step"] for row in json.loads(output.call_args.args[0])["runs"]]
            self.assertEqual(len(steps), 32)
            self.assertEqual({tuple(row[2:4]) for row in steps}, {("warm", 1), ("warm", 2)})

    def test_matrix_host_sources_and_inference_window(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch

        with TemporaryDirectory() as tmp:
            group = Path(tmp)
            raw = group / "raw"
            dest = raw / "cuda-n1-warm-1-python"
            dest.mkdir(parents=True)
            sample = dict(event="sample", preprocess_ms=1, session_ms=2, postprocess_ms=3)
            events = [dict(event="ready", time=1), dict(event="begin", time=2),
                      dict(sample, time=2.2), dict(sample, time=2.8), dict(event="done", time=3)]
            (dest / "result.json").write_text(json.dumps(dict(
                step=["cuda", 1, "warm", 1, "python"], status="complete", started=0, events=events)))

            def read():
                with patch("sys.argv", ["summary", str(raw)]), patch("builtins.print") as output:
                    summary.main()
                report = json.loads(output.call_args.args[0])
                return report["clock_evidence"], report["runs"][0]

            tegra = "host-tegrastats.tsv"
            clocks = "host-clocks.tsv"
            (group / tegra).write_text("".join(
                f"{t}\tRAM 1/2MB cpu@43C VIN_SYS_5V0 1000mW/0 VDD_GPU_SOC 3000mW/0 VDD_CPU_CV 2000mW/0\n"
                for t in (1.75, 2.25, 2.75, 3.25)))
            (group / clocks).write_text("1\t100\t100\t100 100\n2\t800000000\t2000000000\t700000 900000 \n"
                                        "2.5\t1000000000\t2000000000\t900000 900000\n3\t100\t100\t100 100\n")
            evidence, row = read()
            self.assertEqual(evidence["tegrastats_total"], 4)
            self.assertEqual(row["temperatures_c"]["cpu"]["average"], 43)
            self.assertEqual(row["power"]["module_three_rail"]["joules_per_inference"], 3)
            self.assertEqual(row["power"]["VDD_CPU_CV"]["joules_per_inference"], 1)
            host = row["clocks"]["host"]
            self.assertEqual(host["gpu_hz"]["p50"], 900000000)
            self.assertEqual(host["gpu_hz"]["min"], 800000000)
            self.assertEqual(host["emc_hz"]["counts"], {"2000000000": 2})
            self.assertEqual(host["cpu_policy_khz"][0]["p50"], 800000)
            self.assertEqual(host["cpu_policy_khz"][1]["counts"], {"900000": 2})
            (raw / clocks).write_text("bad\n2.1\t\t123\t456\n")
            _, row = read()
            self.assertIsNone(row["clocks"]["host"]["gpu_hz"])
            self.assertEqual(row["clocks"]["host"]["emc_hz"]["min"], 123)
            self.assertEqual(row["power"]["VDD_CPU_CV"]["joules_per_inference"], 1)
            (raw / tegra).write_text("2\tRAM 1/2MB VDD_CPU_CV 4000mW/0\n3\tRAM 1/2MB VDD_CPU_CV 4000mW/0\n")
            _, row = read()
            self.assertEqual(row["power"]["VDD_CPU_CV"]["joules_per_inference"], 2)
            self.assertIsNone(row["power"]["module_three_rail"]["joules_per_inference"])
            for directory in (raw, group):
                for name in (tegra, clocks):
                    (directory / name).unlink()
            evidence, row = read()
            self.assertEqual(evidence["sources"], {"tegrastats": "missing", "clocks": "missing"})
            self.assertIsNone(row["clocks"]["host"])
            self.assertIsNone(row["power"]["VDD_CPU_CV"]["joules_per_inference"])
