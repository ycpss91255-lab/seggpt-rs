import json
from pathlib import Path
import tempfile
import unittest

from tools.attribution import report


class ReportTest(unittest.TestCase):
    def test_reads_layer_sizes_and_counts_unique_scanner_advisories(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            (output / "python-image.json").write_text('[{"Id":"sha256:image","Size":123}]')
            layer = {"Size": "12B", "CreatedBy": "COPY app"}
            (output / "python-layers.jsonl").write_text(json.dumps(layer) + "\n")
            records = [
                {"VulnerabilityID": "CVE-1", "Severity": "HIGH"},
                {"VulnerabilityID": "CVE-1", "Severity": "LOW"},
                {"VulnerabilityID": "GHSA-1", "Severity": "MEDIUM"},
            ]
            scan = {"Results": [{"Class": "os-pkgs", "Vulnerabilities": records}]}
            (output / "trivy-python.json").write_text(json.dumps(scan))
            (output / "python-native.txt").write_text(
                "a  /opt/seggpt/ort/libonnxruntime.so.1\n"
                "b  /opt/seggpt/cuda/libcudnn.so.9\n",
            )
            (output / "python-pip-list.json").write_text('[{"name":"numpy"}]')
            self.assertEqual(report.deployment(output, "python"), {
                "image_id": "sha256:image", "size_bytes": 123, "layers": [layer],
                "dependencies": {"distributions": 1, "native_files": {"ort": 1, "cuda": 1}},
                "scan": {"cves": 1, "advisories": 2,
                         "severity": {"high": 1, "medium": 1}, "classes": ["os-pkgs"]},
            })

    def test_rust_dependencies_exclude_application_and_missing_scan_is_null(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            (output / "rust-image.json").write_text('[{"Id":"sha256:rust","Size":234}]')
            (output / "rust-layers.jsonl").write_text("")
            (output / "rust-cargo-tree.txt").write_text(
                "seggpt_rs v0.1.0\nserde v1.0.0\nserde v1.0.0\n",
            )
            self.assertEqual(report.deployment(output, "rust"), {
                "image_id": "sha256:rust", "size_bytes": 234, "layers": [],
                "dependencies": {"normal_crates": 1, "native_files": None}, "scan": None,
            })
