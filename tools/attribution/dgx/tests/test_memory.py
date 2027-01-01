from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from tools.attribution.dgx import memory


class MemoryTest(unittest.TestCase):
    def test_rollup_requires_all_fields_and_sums_private_pages(self):
        self.assertTrue(hasattr(memory, "rollup"))
        with TemporaryDirectory() as root:
            path = Path(root) / "smaps_rollup"
            with self.assertRaises(OSError):
                memory.rollup(path)
            path.write_text("Rss: 99 kB\n")
            with self.assertRaises(ValueError):
                memory.rollup(path)
            path.write_text("Rss: 99 kB\nPss: 82 kB\nPrivate_Clean: 3 kB\nPrivate_Dirty: 60 kB\nAnonymous: 64 kB\n")
            self.assertEqual(memory.rollup(path), {"rss_kib": 99, "pss_kib": 82, "uss_kib": 63, "anon_kib": 64})

    def test_every_worker_infers_once_before_sampling_and_is_stopped(self):
        self.assertTrue(hasattr(memory, "measure"))
        children = [Mock(pid=i) for i in (11, 12)]
        services = [(["worker"], "a"), (["worker"], "b")]
        with patch.object(memory.subprocess, "Popen", side_effect=children), \
                patch.object(memory.http_runner, "wait_ready"), patch.object(memory.http_load, "post", return_value=200) as post:
            def read(path):
                self.assertEqual(post.call_count, 2)
                return {"rss_kib": int(path.parent.name)}

            with patch.object(memory, "rollup", side_effect=read):
                result = memory.measure(services, b"body", "1,2")
        self.assertEqual([c.args[0] for c in post.call_args_list], ["http://a/infer", "http://b/infer"])
        self.assertEqual(result, {"workers": [{"rss_kib": 11}, {"rss_kib": 12}], "total": {"rss_kib": 23}})
        for child in children:
            child.wait.assert_called_once()

    def test_complete_matrix(self):
        self.assertTrue(hasattr(memory, "plan"))
        rows = memory.plan()
        self.assertEqual(len(rows), 54)
        self.assertEqual(set(rows), {(i, ep, w, v) for i in (1, 2, 3) for ep in ("cuda", "tensorrt")
                                     for w in (1, 2, 4) for v in ("baseline", "optimized", "rust")})
