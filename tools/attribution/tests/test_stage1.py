import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "tools/attribution/stage1.sh"


class StageOneTest(unittest.TestCase):
    def test_build_uses_only_dedicated_builder_and_tags(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            track = home / "seggpt_rs_build/i31"
            track.mkdir(parents=True)
            (track / "repo").symlink_to(ROOT, target_is_directory=True)
            docker = home / "docker"
            docker.write_text("""#!/usr/bin/env python3
import json, sys
with open("docker-calls.jsonl", "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
if sys.argv[1:3] == ["buildx", "inspect"]:
    sys.exit(1)
""")
            docker.chmod(0o755)
            result = subprocess.run(
                ["bash", SCRIPT, "build"],
                env={**os.environ, "HOME": directory, "PATH": f"{home}:{os.environ['PATH']}"},
                capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            calls = [json.loads(line) for line in (track / "docker-calls.jsonl").read_text().splitlines()]
            self.assertIn(["buildx", "create", "--name", "seggpt-remote-i31", "--driver",
                           "docker-container", "--driver-opt", "cpu-quota=6400000",
                           "--driver-opt", "cpu-period=100000"], calls)
            builds = [call for call in calls if call[:2] == ["buildx", "build"]]
            self.assertEqual({call[call.index("-t") + 1] for call in builds}, {
                "seggpt-remote-i31:rust", "seggpt-remote-i31:python",
                "seggpt-remote-i31:cli", "seggpt-remote-i31:trivy",
            })
            for call in builds:
                self.assertIn("--load", call)
                self.assertEqual(call[call.index("--builder") + 1], "seggpt-remote-i31")

    def test_cpu_commands_use_labeled_bounded_containers_without_gpu(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            track = home / "seggpt_rs_build/i31"
            for path in ("data/testset", "models", "golden"):
                (track / path).mkdir(parents=True)
            for path in ("data/testset/cases.json", "models/seggpt_n1.onnx", "models/seggpt_n2.onnx"):
                (track / path).touch()
            docker = home / "docker"
            docker.write_text("""#!/usr/bin/env python3
import json, sys
with open("docker-calls.jsonl", "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
""")
            docker.chmod(0o755)
            result = subprocess.run(
                ["bash", SCRIPT, "cpu"],
                env={**os.environ, "HOME": directory, "PATH": f"{home}:{os.environ['PATH']}"},
                capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            calls = [json.loads(line) for line in (track / "docker-calls.jsonl").read_text().splitlines()]
            self.assertEqual(len(calls), 3)
            for call in calls:
                self.assertEqual(call[:10], [
                    "run", "--rm", "--runtime", "runc", "--cpus", "64", "--name",
                    call[7], "--label", "seggpt.remote=i31",
                ])
                self.assertTrue(call[7].startswith("seggpt-remote-i31-"))
                self.assertTrue({"--gpus", "--device", "--privileged"}.isdisjoint(call))
                self.assertEqual(call[call.index("--network") + 1], "none")
            self.assertIn("--dump-preproc", calls[1])
            self.assertIn("tools.attribution.accuracy", calls[2])

    def test_cleanup_removes_only_track_resources_and_keeps_neighbor_files(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            track = home / "seggpt_rs_build/i31"
            neighbor = track.with_name("i30")
            track.mkdir(parents=True)
            neighbor.mkdir()
            docker = home / "docker"
            docker.write_text("""#!/bin/sh
printf '%s\n' "$*" >> "$HOME/docker-calls"
case "$*" in
  "ps -aq --filter label=seggpt.remote=i31") echo owned-container ;;
  "volume ls -q --filter label=seggpt.remote=i31") echo seggpt-remote-i31-cache ;;
esac
""")
            docker.chmod(0o755)
            result = subprocess.run(
                ["bash", SCRIPT, "cleanup"],
                env={**os.environ, "HOME": directory, "PATH": f"{home}:{os.environ['PATH']}"},
                capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(track.exists())
            self.assertTrue(neighbor.is_dir())
            calls = (home / "docker-calls").read_text().splitlines()
            self.assertIn("rm -f owned-container", calls)
            self.assertIn("volume rm seggpt-remote-i31-cache", calls)
            self.assertIn("buildx rm seggpt-remote-i31", calls)
            self.assertTrue(all("prune" not in call for call in calls))
