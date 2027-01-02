from pathlib import Path
import unittest


JP7 = Path(__file__).resolve().parents[1] / "jp7"


class Jp7Test(unittest.TestCase):
    def test_matrix_and_queue_default_to_six_pairs_before_overrides(self):
        matrix = (JP7 / "matrix.sh").read_text()
        queue = (JP7 / "queue.sh").read_text()
        self.assertIn('set -- --warm-pairs 6 "$@"', matrix)
        self.assertIn('set -- --cold-pairs 6 "$@"', matrix)
        self.assertIn('--ep "$ep" --n "$n" "$@"', matrix)
        self.assertIn('baseline=(--mode warm --mode cold --warm-pairs 6 --cold-pairs 6)', queue)
        self.assertIn('"$here/matrix.sh" "$v2/$name" "${args[@]}"', queue)

    def test_resume_requires_matching_matrix_arguments(self):
        queue = (JP7 / "queue.sh").read_text()
        matrix = (JP7 / "matrix.sh").read_text()
        self.assertIn('log "MATRIX_DONE $*"', matrix)
        self.assertIn('[[ $last == *" MATRIX_DONE ${args[*]}" ]]', queue)

    def test_smoke_requires_done_without_failures(self):
        from tempfile import TemporaryDirectory

        queue = (JP7 / "queue.sh").read_text()
        self.assertIn('queue_state prepare "$ws" "$v2"', queue)
        self.assertNotIn('rm -rf "$v2/smoke"', queue)
        from tools.attribution.jetson.jp7.smoke_status import complete

        with TemporaryDirectory() as directory:
            path = Path(directory) / "runner.log"
            self.assertFalse(complete(path))
            for content, expected in (
                ("runner exit=0\n", False),
                ("runner exit=0\nmaps exit=0\ncuda-n1-smoke-1-python failed\nSMOKE_DONE\n", False),
                ("runner exit=0\nmaps exit=0\nSMOKE_DONE\ntensorrt-n8-smoke-1-rust failed\n", False),
                ("runner exit=0\nmaps exit=0\nSMOKE_DONE\n", True),
            ):
                path.write_text(content)
                self.assertEqual(complete(path), expected, content)

    def test_maps_require_each_library_family_per_worker(self):
        self.assertTrue((JP7 / "maps_probe.py").exists())
        from tools.attribution.jetson.jp7.maps_probe import validate
        common = ["libonnxruntime_providers_tensorrt.so", "libonnxruntime_providers_cuda.so",
                  "libnvinfer.so.10", "libnvinfer_plugin.so.10", "libcudnn.so.9",
                  "libcublas.so.13", "libcublasLt.so.13", "libcudart.so.13"]
        for lang, core in (("python", "onnxruntime_pybind11_state.cpython-311-aarch64-linux-gnu.so"),
                           ("rust", "libonnxruntime.so.1.24.0")):
            names = common + [core]
            validate(lang, names)
            for missing in names:
                with self.subTest(missing=missing), self.assertRaises(ValueError):
                    validate(lang, [name for name in names if name != missing])

    def test_maps_wait_for_session_and_keep_worker_alive_until_capture(self):
        import sys
        from tempfile import TemporaryDirectory
        from unittest.mock import patch

        self.assertTrue((JP7 / "maps_probe.py").exists())
        from tools.attribution.jetson.jp7 import maps_probe
        program = """import json, os
for stage in ('ready', 'begin', 'sample', 'done'):
    print('I35 ' + json.dumps(dict(event=stage, pid=os.getpid())), flush=True)
with open(os.environ['I35_MASK'], 'wb') as f:
    f.write(b'x' * 300000)
"""
        def capture(pid, language):
            self.assertTrue(Path(f"/proc/{pid}/maps").is_file())
            return ["evidence"]

        with TemporaryDirectory() as tmp, patch.object(maps_probe, "capture", side_effect=capture) as read:
            self.assertEqual(maps_probe.probe("python", [sys.executable, "-c", program], tmp), ["evidence"])
            read.assert_called_once()
            for bad in ("pass", program.replace("'ready', ", "").split("with open")[0]):
                with self.assertRaises(RuntimeError):
                    maps_probe.probe("python", [sys.executable, "-c", bad], tmp)

    def test_smoke_requires_maps_success_and_rejects_legacy_log(self):
        from tools.attribution.jetson.jp7.smoke_status import complete
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as tmp:
            log = Path(tmp) / "runner.log"
            log.write_text("runner exit=0\nSMOKE_DONE\n")
            self.assertFalse(complete(log))
            log.write_text("runner exit=0\nmaps exit=0\nSMOKE_DONE\n")
            self.assertTrue(complete(log))
        self.assertIn("tools.attribution.jetson.jp7.maps_probe", (JP7 / "smoke.sh").read_text())

    def test_maps_hash_real_files_once_and_propagate_read_errors(self):
        import hashlib
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from tools.attribution.jetson.jp7 import maps_probe

        with TemporaryDirectory() as tmp:
            lib = Path(tmp) / "test library.so.1"
            lib.write_bytes(b"sample")
            lines = f"1-2 r-xp 0 00:00 1 {lib}\n" * 2
            with patch.object(Path, "read_text", return_value=lines), patch.object(maps_probe, "validate"):
                self.assertEqual(maps_probe.capture(10, "rust"),
                                 [f"rust {hashlib.sha256(b'sample').hexdigest()}  {lib}"])
                lib.unlink()
                with self.assertRaises(FileNotFoundError):
                    maps_probe.capture(10, "rust")

    def test_legacy_scripts_use_explicit_workspace_and_sibling_baseline(self):
        legacy = JP7 / "legacy"
        for name in ("baseline.sh", "trt-l3.sh"):
            script = legacy / name
            self.assertTrue(script.is_file(), name)
            text = script.read_text()
            self.assertIn("SEGGPT_JETSON_WORKSPACE:?", text)
            self.assertNotIn("$HOME", text)
            self.assertNotIn("seggpt-rs-i46", text)
            self.assertNotIn("uptime; who;", text)
            self.assertIn("#46", text)
        rebuild = (legacy / "trt-l3.sh").read_text()
        self.assertIn('"$here/baseline.sh"', rebuild)
        self.assertIn("--builder-level 3", rebuild)
