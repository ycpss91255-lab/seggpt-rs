import hashlib
from pathlib import Path
import tempfile
import unittest

from tools.attribution import round2_runtime_libraries


class RuntimeLibraryTests(unittest.TestCase):
    def test_hashes_only_mapped_engine_libraries_and_deduplicates_segments(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "opt/seggpt/lib/libonnxruntime.so.1"
            path.parent.mkdir(parents=True)
            path.write_bytes(b"ORT")
            prefix = "7f-8f r-xp 00000000 00:24 125 "
            maps = [prefix + name for name in (
                "/opt/seggpt/lib/libonnxruntime.so.1",
                "/opt/seggpt/lib/libonnxruntime.so.1",
                "/usr/lib/libc.so.6",
            )]
            self.assertEqual(round2_runtime_libraries.inventory(maps, root), {
                "/opt/seggpt/lib/libonnxruntime.so.1": hashlib.sha256(b"ORT").hexdigest(),
            })

    def test_does_not_mistake_deleted_mapping_for_replacement_on_disk(self):
        with self.assertRaisesRegex(ValueError, "deleted"):
            round2_runtime_libraries.inventory(
                ["7f-8f r-xp 00000000 00:24 125 /opt/seggpt/lib/libnvinfer.so.10 (deleted)"],
                Path("/"),
            )
