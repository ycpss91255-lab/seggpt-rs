import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools.attribution.dgx import http_load, http_runner


class VerifyTest(unittest.TestCase):
    def test_verification_records_all_responses_before_failing(self):
        self.assertTrue(hasattr(http_load, "post_response"))
        good = {"shape": [1, 1, 3], "class_id": [0], "mask": [True, False, True],
                "inference_latency_ms": 1, "gpu_mem_mb": 0}
        replies = [(200, json.dumps(good).encode())] * 32
        for i, changes in enumerate(({"mask": [True, False, False]}, {"mask": [True] * 3},
                                     {"mask": [False] * 3}, {"shape": [1, 1, 4]}, {"class_id": [1]}), 1):
            replies[i] = (200, json.dumps({**good, **changes}).encode())
        replies[6:9] = [(200, b"{}"), (429, b"busy"), (200, b"invalid")]
        for valid in (False, True):
            with TemporaryDirectory() as root, patch("sys.argv", ["runner", root, root, root, root, "--verify"]), \
                    patch.object(http_runner.telemetry, "big_cores", return_value={1}), \
                    patch.object(http_runner, "request", return_value=b"body"), \
                    patch.object(http_runner, "wait_ready"), patch.object(http_runner.subprocess, "Popen") as start, \
                    patch.object(http_load, "post_response", side_effect=[replies[0]] * 32 if valid else replies), \
                    patch.object(http_runner, "drive", side_effect=AssertionError):
                if valid:
                    http_runner.main()
                else:
                    with self.assertRaises(SystemExit) as error:
                        http_runner.main()
                    self.assertNotEqual(error.exception.code, 0)
                rows = json.loads((Path(root) / "http-verify.json").read_text())
                self.assertEqual(start.call_count, 16)
                self.assertEqual(len(rows), 32)
                self.assertEqual({(r["ep"], r["n"], r["variant"], r["attempt"]) for r in rows},
                                 {(ep, n, v, i) for ep in ("cuda", "tensorrt") for n in (1, 2)
                                  for v in ("baseline", "optimized", "split", "rust") for i in (1, 2)})
                self.assertFalse(any("mask" in row for row in rows))
                self.assertEqual(rows[0]["mask_sha256"], hashlib.sha256(bytes([1, 0, 1])).hexdigest())
                self.assertEqual((rows[0]["mask_length"], rows[0]["true_fraction"]), (3, 2 / 3))
                if valid:
                    self.assertTrue(all(row["ok"] for row in rows))
                else:
                    self.assertEqual(rows[1]["different_pixels"], 1)
                    self.assertEqual(rows[7]["status"], 429)
                    self.assertFalse(any(row["ok"] for row in rows[1:9]))
                    self.assertTrue(rows[16]["ok"])


class CoresTest(unittest.TestCase):
    def test_four_placements_share_one_rate_and_keep_the_client_fixed(self):
        versions = ["split-mixed", "split-big", "rust-mixed", "rust-big"]
        launches = []
        pilots = iter([9, 8, 5, 7])

        def drive(body, cpus, rate, parallel, duration, addresses):
            self.assertEqual((cpus, len(addresses)), ("0,1", 2))
            if duration == 15:
                self.assertEqual((rate, parallel), (None, 2))
                return {"minutes": [{"completed_per_second": next(pilots)}]}
            if duration == 60:
                self.assertIn((rate, parallel), [(None, 2), (4, 8)])
            return {}

        def start(command, **kwargs):
            from unittest.mock import Mock
            for key, value in http_runner.RETAIN.items():
                self.assertEqual(kwargs["env"][key], value)
            launches.append(command)
            return Mock(args=command)

        with TemporaryDirectory() as root, patch("sys.argv", ["runner", root, root, root, root, "--cores"]), \
                patch.object(http_runner.telemetry, "big_cores", return_value=set(range(10, 20))), \
                patch.object(http_runner.os, "cpu_count", return_value=20), \
                patch.object(http_runner.telemetry, "Sampler"), patch.object(http_runner, "wait_quiet", return_value={}), \
                patch.object(http_runner, "request", return_value=b"body"), patch.object(http_runner, "wait_ready"), \
                patch.object(http_runner.subprocess, "Popen", side_effect=start), \
                patch.object(http_runner, "drive", side_effect=drive), patch("builtins.print"):
            rates = Path(root) / "http-rates.json"
            rates.write_text('{"parser-tensorrt-n1-w2": {}, "tensorrt-n1-w2": {}}')
            try:
                http_runner.main()
            except SystemExit as error:
                self.fail(error)
            records = json.loads(rates.read_text())
            self.assertEqual(len(records), 3)
            self.assertEqual(records["cores-tensorrt-n1-w2"]["offered_per_second"], 4)
            self.assertEqual(len(list(Path(root).glob("*/result.json"))), 24)
            order = versions.copy()
            for pair in (1, 2, 3):
                order.extend(versions[pair-1:] + versions[:pair-1])
                for version in versions:
                    for load in ("closed", "open"):
                        path = Path(root) / f"http-cores-tensorrt-n1-w2-{load}-p{pair}-{version}"
                        cell = json.loads((path / "result.json").read_text())["cell"]
                        self.assertEqual((cell["suite"], cell["variant"]), ("http-cores", version))
                        self.assertEqual(cell["language"], "rust" if version.startswith("rust") else "python")
            self.assertEqual(len(launches), 32)
            for i, version in enumerate(order):
                start_cpu = 10 if version.endswith("big") else 2
                cpus = ",".join(map(str, range(start_cpu, 20)))
                expected = http_runner.fleet("tensorrt", 1, version.split("-")[0], 2, Path(root), Path(root))
                self.assertEqual(launches[2*i:2*i+2], [["taskset", "-c", cpus, *cmd] for cmd, _ in expected])
