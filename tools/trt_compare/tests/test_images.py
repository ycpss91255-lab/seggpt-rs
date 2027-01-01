from pathlib import Path
import re
import unittest

from tools.trt_compare import images


def inventory(**changes):
    value = {"packages": {"libc6": "2.39"}, "environment": ["CUDA_VERSION=13.4.1"],
             "files": {"/usr/lib/libcudnn.so.9": "aaa"}, "owned": []}
    return value | changes


class DifferenceTest(unittest.TestCase):
    def compare(self, left, right):
        return images.compare({"trt10": inventory(**left), "trt11": inventory(**right)})

    def test_tensorrt_packages_and_their_files_are_the_only_allowed_difference(self):
        base = inventory()
        sides = [{"packages": base["packages"] | {f"libnvinfer{major}": str(major)},
                  "files": base["files"] | {f"/usr/lib/libnvinfer.so.{major}": str(major),
                                            f"/var/lib/dpkg/info/libnvinfer{major}.list": "x",
                                            "/var/lib/dpkg/status": str(major),
                                            "/etc/ld.so.cache": str(major)},
                  "owned": [f"/usr/lib/libnvinfer.so.{major}"]} for major in (10, 11)]
        report = self.compare(*sides)
        self.assertEqual(report["unexpected"], [])
        self.assertEqual(report["packages"]["libnvinfer10"], {"trt10": "10", "trt11": None})
        self.assertEqual(report["files"]["tensorrt"],
                         ["/usr/lib/libnvinfer.so.10", "/usr/lib/libnvinfer.so.11"])
        self.assertEqual(report["files"]["identical"], 1)

    def test_a_link_counts_as_tensorrt_only_when_its_target_does(self):
        sides = [{"files": {f"/usr/lib/libnvinfer.so.{major}": str(major),
                            "/usr/lib/soname": f"-> libnvinfer.so.{major}",
                            "/usr/lib/other": f"-> libcudnn.so.{major}"},
                  "owned": [f"/usr/lib/libnvinfer.so.{major}"]} for major in (10, 11)]
        report = self.compare(*sides)
        self.assertIn("/usr/lib/soname", report["files"]["tensorrt"])
        self.assertEqual(report["unexpected"], ["file /usr/lib/other"])

    def test_cuda_or_cudnn_drift_is_reported(self):
        report = self.compare({}, {"packages": {"libc6": "2.39", "libcudnn9-cuda-13": "9.27"},
                                   "environment": ["CUDA_VERSION=13.4.2"],
                                   "files": {"/usr/lib/libcudnn.so.9": "bbb"}})
        self.assertEqual(report["unexpected"], [
            "environment CUDA_VERSION=13.4.1", "environment CUDA_VERSION=13.4.2",
            "file /usr/lib/libcudnn.so.9", "package libcudnn9-cuda-13"])


class PinTest(unittest.TestCase):
    def test_both_images_share_one_base_and_install_the_same_package_set(self):
        text = (Path(images.__file__).parent / "image/Dockerfile").read_text()
        external = [line.split()[1] for line in text.splitlines()
                    if re.match(r"FROM (?!scratch |\$)", line)]
        self.assertEqual(len(external), 1)
        self.assertRegex(external[0], r"@sha256:[0-9a-f]{64}$")
        stages = dict(re.findall(r"(?ms)^FROM scratch AS (\w+)\n(.*?)(?=^FROM)", text))
        self.assertEqual(set(stages), set(images.IMAGES))
        packages = {}
        for version, body in stages.items():
            added = re.findall(r"(?m)^ADD --checksum=sha256:[0-9a-f]{64} \S+/([^/\s]+)_(\S+)_arm64\.deb",
                               body)
            self.assertEqual(len(added), body.count("ADD "))
            self.assertEqual(len({release for _, release in added}), 1)
            packages[version] = {name.removesuffix(version[3:]) for name, _ in added}
        self.assertEqual(packages["trt10"], packages["trt11"])
        self.assertIn("libnvinfer-bin", packages["trt10"])


if __name__ == "__main__":
    unittest.main()
