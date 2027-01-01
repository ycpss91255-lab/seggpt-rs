import ipaddress
import json
from pathlib import Path
import tarfile
import tempfile
import unittest

from tools.trt_compare import public_data


# RFC 5737 的文件用網段，不是實際主機。
ADDRESS = str(ipaddress.ip_network((0xC0000200, 24))[9])


class PublicDataTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.cell = self.root / "raw/build-n1-r1-trt10"
        self.cell.mkdir(parents=True)

    def packed(self, **files):
        for name, text in files.items():
            (self.cell / name).write_text(text)
        output = self.root / "data.tar.gz"
        public_data.pack(self.root / "raw", output, ["lab-host"])
        with tarfile.open(output) as archive:
            return {member.name: archive.extractfile(member).read().decode()
                    for member in archive.getmembers()}

    def test_private_identifiers_are_removed_from_logs(self):
        text = self.packed(**{"trtexec.log": (
            "1.0\tDevice 0: \"Orin\" UUID: GPU-00000000-1111-2222-3333-444444444444\n"
            f"2.0\thost lab-host user@lab-host {ADDRESS} /home/someone/file\n")}
        )["raw/build-n1-r1-trt10/trtexec.log"]
        self.assertIn("UUID: <gpu>", text)
        for private in ("444444444444", "lab-host", ADDRESS, "/home", "someone"):
            self.assertNotIn(private, text)

    def test_measurements_survive_and_json_stays_valid(self):
        sample = {"time": 1.5, "tegrastats": "01-01-2027 08:21:06 cpu@46.812C VDD_CPU_CV 1214mW/1mW"}
        result = {"image": "nvcr.io/nvidia/tensorrt@sha256:c8b988f5", "governors": {"policy0": "schedutil"},
                  "arguments": ["--onnx=/onnx/seggpt_n1.onnx"]}
        files = self.packed(**{"signals.jsonl": json.dumps(sample) + "\n",
                               "result.json": json.dumps(result)})
        prefix = "raw/build-n1-r1-trt10/"
        self.assertEqual(json.loads(files[prefix + "signals.jsonl"]), sample)
        self.assertEqual(json.loads(files[prefix + "result.json"]), result)

    def test_engine_and_unknown_files_are_not_published(self):
        files = self.packed(**{"trt10-n1.plan": "weights", "notes.txt": "x", "times.json": "[]"})
        self.assertEqual(list(files), ["raw/build-n1-r1-trt10/times.json"])

    def test_output_comparison_is_published_without_raw_tensors(self):
        files = self.packed(**{"outputs.json": "{}", "trt10.json": "[]"})
        self.assertEqual(list(files), ["raw/build-n1-r1-trt10/outputs.json"])

    def test_options_are_sanitized_and_dpkg_versions_survive(self):
        path = str(Path("/", "home", "example", "model.onnx"))
        (self.root / "raw/options.json").write_text(json.dumps({"Model": path}))
        images = self.root / "raw/images"
        images.mkdir()
        listings = {}
        for major in ("10", "11"):
            version = ".".join((major, "4", "0", "12"))
            name = f"dpkg-l-trt{major}.txt"
            listings[f"raw/images/{name}"] = f"ii  libnvinfer{major}  {version}  arm64\n"
            (images / name).write_text(listings[f"raw/images/{name}"])
        files = self.packed()
        self.assertEqual(json.loads(files.pop("raw/options.json")), {"Model": "<path>"})
        self.assertEqual(files, listings)

    def test_image_evidence_is_published_with_package_versions_intact(self):
        version = ".".join(("10", "16", "1", "11")) + "-1+cuda13.2"
        files = self.packed(**{"images.json": json.dumps({"trt10": version}),
                               "packages-trt10.txt": f"libnvinfer10 {version}\n"})
        self.assertEqual(sorted(files), ["raw/build-n1-r1-trt10/images.json",
                                         "raw/build-n1-r1-trt10/packages-trt10.txt"])
        for text in files.values():
            self.assertIn(version, text)


if __name__ == "__main__":
    unittest.main()
