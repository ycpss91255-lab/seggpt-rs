import io
from pathlib import Path
import tarfile
from tempfile import TemporaryDirectory
import unittest

from tools.attribution.dgx import public_data


class PublicDataTest(unittest.TestCase):
    def test_archive_keeps_measurements_and_redacts_private_text(self):
        with TemporaryDirectory() as root:
            cell = Path(root) / "timing-cuda"
            cell.mkdir()
            (cell / "result.json").write_text('{"time": 12.5, "model": "/ws/models/a.onnx"}\n')
            (cell / "gpu.jsonl").write_text('{"time": 1798764079.25, "power_w": 50.1}\n')
            (cell / "stderr.log").write_text("user@secret-box 192.0.2.7 at SECRET-BOX\n")
            (cell / "mask.f32").write_bytes(b"\xff\xfe")
            output = io.BytesIO()
            public_data.archive(Path(root), output, ["secret-box"])
            output.seek(0)
            with tarfile.open(fileobj=output) as data:
                files = {name: data.extractfile(name).read().decode() for name in data.getnames()}
        self.assertEqual(set(files), {"raw/timing-cuda/result.json", "raw/timing-cuda/gpu.jsonl",
                                      "raw/timing-cuda/stderr.log"})
        self.assertIn("1798764079.25", files["raw/timing-cuda/gpu.jsonl"])
        text = "".join(files.values()).lower()
        for private in ("secret-box", "192.0.2.7", "/ws/"):
            self.assertNotIn(private, text)

    def test_private_directory_names_are_rejected(self):
        with TemporaryDirectory() as root:
            cell = Path(root) / "secret-box-run"
            cell.mkdir()
            (cell / "result.json").write_text("{}")
            with self.assertRaises(ValueError):
                public_data.archive(Path(root), io.BytesIO(), ["secret-box"])
