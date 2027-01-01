import io
import sys
from pathlib import Path
import tarfile
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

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

    def test_startup_uses_selected_archive_root(self):
        with TemporaryDirectory() as root:
            (Path(root) / "startup.json").write_text("{}")
            output = Path(root) / "public.tar.gz"
            with patch.object(sys, "argv", ["public_data", root, str(output), "--prefix", "round3"]):
                try:
                    public_data.main()
                except SystemExit as error:
                    self.fail(error)
            with tarfile.open(output) as data:
                self.assertEqual(data.getnames(), ["round3/startup.json"])

    def test_residual_identifier_does_not_replace_existing_output(self):
        with TemporaryDirectory() as root:
            (Path(root) / "machine.json").write_text("{}")
            (Path(root) / "stderr.log").write_text("private")
            output = Path(root) / "public.tar.gz"
            output.write_bytes(b"original")
            with patch.object(sys, "argv", ["public_data", root, str(output), "--omit", "private", "--omit", "DGX"]):
                with self.assertRaises(ValueError):
                    public_data.main()
            self.assertEqual(output.read_bytes(), b"original")

    def test_diagnostic_files_are_public(self):
        self.assertTrue({"memory.json", "png.json", "importtime.log"} <= public_data.PUBLIC_FILES)

    def test_http_verification_report_is_archived_without_response_files(self):
        with TemporaryDirectory() as root:
            (Path(root) / "http-verify.json").write_text('[{"different_pixels":0}]')
            (Path(root) / "response.json").write_text('{"mask":[true,false]}')
            output = io.BytesIO()
            public_data.archive(Path(root), output, [])
            output.seek(0)
            with tarfile.open(fileobj=output) as data:
                self.assertEqual(data.getnames(), ["raw/http-verify.json"])
                self.assertEqual(data.extractfile("raw/http-verify.json").read(), b'[{"different_pixels":0}]')
