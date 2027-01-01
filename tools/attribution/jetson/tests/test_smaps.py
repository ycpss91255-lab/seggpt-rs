from pathlib import Path
from tempfile import TemporaryDirectory
import unittest


def mapping(name, rss, anon):
    return (f"1000-2000 rw-p 00000000 00:00 0 {name}\n"
            f"Rss: {rss} kB\nAnonymous: {anon} kB\n")


class SmapsTest(unittest.TestCase):
    def test_anonymous_cow_shmem_and_gpu_are_not_double_counted(self):
        self.assertTrue(Path(__file__).parents[1].joinpath("smaps.py").exists())
        from tools.attribution.jetson.smaps import breakdown
        data = (mapping("[heap]", 20, 20) + mapping("/a/libcuda.so.1", 18, 3)
                + mapping("/a/libcuda.so.1", 2, 0) + mapping("/dev/nvhost-gpu", 0, 0)
                + mapping("/dev/shm/shared", 4, 0) + mapping("/models/a.engine", 21, 1))
        row = breakdown("Rss: 66 kB\nAnonymous: 24 kB\n", data, limit=1)
        self.assertEqual(row["rss_kib"], 66)
        self.assertEqual(row["mapped_rss_kib"], 65)
        self.assertEqual(row["anonymous_kib"], 24)
        self.assertEqual(row["file_kib"], 37)
        self.assertEqual(row["other_kib"], 4)
        self.assertEqual(row["top_files_kib"], {"/models/a.engine": 20})
        self.assertEqual(row["gpu_mappings_kib"], {"/a/libcuda.so.1": 17, "/dev/nvhost-gpu": 0})
        self.assertEqual(row["gpu_kib"], 17)

    def test_snapshot_uses_worker_pid_and_rejects_missing_fields(self):
        self.assertTrue(Path(__file__).parents[1].joinpath("smaps.py").exists())
        from tools.attribution.jetson.smaps import snapshot
        with TemporaryDirectory() as tmp:
            proc = Path(tmp) / "42"
            proc.mkdir()
            (proc / "smaps_rollup").write_text("Rss: 5 kB\nAnonymous: 3 kB\n")
            (proc / "smaps").write_text(mapping("/lib/test.so", 5, 3))
            self.assertEqual(snapshot(42, Path(tmp))["file_kib"], 2)
            with self.assertRaises(FileNotFoundError):
                snapshot(43, Path(tmp))
            for malformed in ["", mapping("", 2, 5), mapping("", 3, 0).split("Anonymous")[0]]:
                (proc / "smaps").write_text(malformed)
                with self.assertRaises(ValueError):
                    snapshot(42, Path(tmp))
