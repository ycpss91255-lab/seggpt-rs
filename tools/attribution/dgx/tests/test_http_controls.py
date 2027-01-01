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
