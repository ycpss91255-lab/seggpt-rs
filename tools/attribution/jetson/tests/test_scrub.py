import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest


class ScrubTest(unittest.TestCase):
    def setUp(self):
        self.assertTrue((Path(__file__).parents[1] / "scrub.py").is_file())
        from tools.attribution.jetson import scrub
        self.scrub = scrub
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.source = Path(tmp.name) / "input"
        self.out = self.source.with_name("copy")
        self.source.mkdir()

    def test_copy_redacts_across_files_and_preserves_sensor_data(self):
        state = self.source / "host-state.txt"
        original = ("== before\nuptime\nalpha pts/0 2026-01-01 10:00 (remote)\n"
                    "beta :0 2026-01-01 10:00 (:0)\nNV Power Mode\n== after\n")
        state.write_text(original)
        path = "/" + "home/alpha/project_ws"
        (self.source / "inputs.txt").write_text(f"{path}/cache/a.onnx\nalpha beta gamma\n")
        (self.source / "result.json").write_text(json.dumps(dict(other_users=["gamma"], model=path)))
        (self.source / "matrix.log").write_text("gate pass users=alpha beta gamma \n")
        (self.source / "host-tegrastats.tsv").write_text("cpu@43.2C GPU@41C 1%@2201\n")
        (self.source / "mask.u8").write_bytes(bytes([0, 255]))
        self.scrub.main([str(self.source), str(self.out)])
        self.assertEqual(state.read_text(), original)
        self.assertEqual((self.out / state.name).read_text(), "== before\nuptime\nNV Power Mode\n== after\n")
        self.assertEqual((self.out / "inputs.txt").read_text(),
                         "<workspace>/cache/a.onnx\n<user> <user> <user>\n")
        self.assertEqual(json.loads((self.out / "result.json").read_text())["other_users"], ["<user>"])
        self.assertEqual((self.out / "mask.u8").read_bytes(), bytes([0, 255]))

    def test_scanner_lists_all_locations_without_publishing(self):
        for i, value in enumerate((".".join(["192", "0", "2", "1"]), "name" + "@" + "box",
                                   "node" + ".local", "hostname=box", "jetson" + "-lab42")):
            (self.source / f"log{i}").write_text("safe\n" + value)
        with self.assertRaises(ValueError) as error:
            self.scrub.main([str(self.source), str(self.out)])
        for i in range(5):
            self.assertIn(f"log{i}:2", str(error.exception))
        self.assertFalse(self.out.exists())

    def test_no_overlap_or_links(self):
        link = self.source / "alias"
        link.symlink_to(self.source)
        for out in (self.source, self.source / "nested", self.out):
            with self.assertRaises(ValueError):
                self.scrub.main([str(self.source), str(out)])
        self.assertTrue(link.is_symlink())

    def test_container_paths_and_explicit_workspace(self):
        other = "/" + "mnt/data/project"
        (self.source / "paths").write_text(f"{other}/cache/foo /ws/data/file /tmp/run/log\n")
        self.scrub.main([str(self.source), str(self.out), "--workspace", other])
        self.assertEqual((self.out / "paths").read_text(),
                         "<workspace>/cache/foo <workspace>/data/file <workspace>/run/log\n")

    def test_rejects_host_in_json_and_unknown_mask(self):
        file = self.source / "data.json"
        file.write_text(json.dumps({"hostname": "box"}))
        with self.assertRaisesRegex(ValueError, "data.json:1"):
            self.scrub.main([str(self.source), str(self.out)])
        file.write_text("{}")
        (self.source / "mask.u8").write_bytes(b"unexpected")
        with self.assertRaises(ValueError):
            self.scrub.main([str(self.source), str(self.out)])
