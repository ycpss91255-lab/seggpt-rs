import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "tools/attribution/stage1.sh"
QUEUE = SCRIPT.with_name("stage1-local-queue.sh")


class StageOneTest(unittest.TestCase):
    def local_fixture(self):
        temp = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(temp.cleanup)
        work = Path(temp.name)
        docker = work / "docker"
        docker.write_text("""#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
with open(os.environ["I31_TEST_CALLS"], "a") as f:
    f.write(json.dumps(args) + "\\n")
if args == ["ps", "--format", "{{.Names}}"] and os.environ.get("I31_TEST_ACTIVE"):
    state = Path(os.environ["I31_TEST_CALLS"]).with_suffix(".active")
    if not state.exists():
        print(os.environ["I31_TEST_ACTIVE"])
        state.touch()
elif args == ["ps", "-q"]:
    print(os.environ.get("I31_TEST_BUSY", ""), end="")
elif args[:2] == ["image", "inspect"] and len(args) == 3:
    sys.exit(0 if args[2] in os.environ.get("I31_TEST_BUILT", "").split(",") else 1)
elif args[:2] == ["buildx", "inspect"]:
    sys.exit(0 if os.environ.get("I31_TEST_BUILDERS") else 1)
elif args[:2] == ["buildx", "bake"]:
    Path(args[args.index("--metadata-file") + 1]).write_text("{}")
elif args[:2] == ["buildx", "ls"] and os.environ.get("I31_TEST_BUILDERS"):
    print("seggpt-local-i31*\\nseggpt-i31-desktop\\nneighbor")
elif args[:2] == ["image", "ls"]:
    print("seggpt-local-i31:rust\\nseggpt-i31-desktop:python\\nneighbor:latest")
elif args[:2] == ["image", "save"]:
    Path(args[3]).touch()
elif args[:1] == ["run"] and "--cpus" in args:
    if int(args[args.index("--cpus") + 1]) > int(os.environ.get("I31_TEST_CPU_CAP", "64")):
        print("CPU request exceeds the daemon limit", file=sys.stderr)
        sys.exit(125)
""")
        docker.chmod(0o755)
        awk = work / "awk"
        awk.write_text(f"""#!/bin/bash
if [[ "$2" == /proc/meminfo ]]; then
    exit "${{I31_TEST_MEMORY_STATUS:-0}}"
fi
exec "{shutil.which('awk')}" "$@"
""")
        awk.chmod(0o755)
        calls = work / "docker-calls.jsonl"
        env = {
            **os.environ, "PATH": f"{work}:{os.environ['PATH']}",
            "I31_TEST_CALLS": str(calls), "SEGGPT_I31_WORKSPACE": str(work),
        }
        return work, calls, env

    def test_local_build_bakes_all_deployment_images_together_and_serializes_scanner_build(self):
        work, calls, env = self.local_fixture()
        result = subprocess.run(
            ["bash", SCRIPT, "--local", "build", work / "stage"], env=env,
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        commands = [json.loads(line) for line in calls.read_text().splitlines()]
        bakes = [(i, call) for i, call in enumerate(commands) if call[:2] == ["buildx", "bake"]]
        self.assertEqual(len(bakes), 1)
        bake_index, bake = bakes[0]
        self.assertTrue((work / "stage/deployment-build.json").is_file())
        self.assertIn("--load", bake)
        self.assertIn("--allow", bake)
        self.assertEqual(bake[bake.index("--allow") + 1], f"fs.read={ROOT}")
        self.assertEqual(bake[bake.index("-f") + 1], str(SCRIPT.with_name("stage1-bake.hcl")))
        self.assertEqual(bake[bake.index("--builder") + 1], "seggpt-local-i31")
        self.assertEqual(commands[bake_index - 1], ["ps", "--format", "{{.Names}}"])
        builds = [(i, call) for i, call in enumerate(commands) if call[:2] == ["buildx", "build"]]
        self.assertEqual([call[call.index("-t") + 1] for _, call in builds],
                         ["seggpt-local-i31:trivy"])
        for index, call in builds:
            self.assertEqual(commands[index - 1], ["ps", "--format", "{{.Names}}"])
            self.assertEqual(call[call.index("--builder") + 1], "seggpt-local-i31")
            self.assertIn("seggpt.local=i31", call)
        self.assertEqual(commands.count(["buildx", "stop", "seggpt-local-i31"]), 2)
        config = SCRIPT.with_name("stage1-bake.hcl").read_text()
        for target, tag in (("runtime", "rust"), ("attribution-python", "python"),
                            ("attribution-cli", "cli")):
            self.assertIn(f'target   = "{target}"', config)
            self.assertIn(f'seggpt-local-i31:{tag}', config)
        self.assertIn('CARGO_BUILD_JOBS = "12"', config)
        builder, = [call for call in commands if call[:2] == ["buildx", "create"]]
        self.assertFalse(any("cpu-quota=" in arg or "cpu-period=" in arg for arg in builder))

    def test_local_inventory_runs_without_remote_cpu_quota_on_32_cpu_daemon(self):
        work, calls, env = self.local_fixture()
        result = subprocess.run(
            ["bash", SCRIPT, "--local", "inventory", work / "stage"],
            env={**env, "I31_TEST_CPU_CAP": "32",
                 "I31_TEST_BUILT": "seggpt-local-i31:python,seggpt-local-i31:rust"},
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        commands = [json.loads(line) for line in calls.read_text().splitlines()]
        containers = [call for call in commands if call[0] == "run"]
        self.assertEqual(len(containers), 4)
        self.assertTrue(all("--cpus" not in call and "seggpt.local=i31" in call
                            for call in containers))
        self.assertIn("seggpt-local-i31:cli", containers[1])
        self.assertTrue(all("seggpt-i31-desktop:python" not in call for call in containers))

    def test_local_build_waits_for_foreign_container(self):
        work, calls, env = self.local_fixture()
        result = subprocess.run(
            ["bash", SCRIPT, "--local", "build", work / "stage"],
            env={**env, "I31_TEST_ACTIVE": "another-container"}, capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        commands = [json.loads(line) for line in calls.read_text().splitlines()]
        self.assertEqual(commands[:2], [["ps", "--format", "{{.Names}}"]] * 2)
        self.assertIn("等待其他容器", result.stderr)

    def test_local_build_quiesces_own_builder_and_rebakes_an_unpaired_rust_image(self):
        work, calls, env = self.local_fixture()
        result = subprocess.run(
            ["bash", SCRIPT, "--local", "build", work / "stage"],
            env={**env, "I31_TEST_ACTIVE": "buildx_buildkit_seggpt-local-i310",
                 "I31_TEST_BUILT": "seggpt-local-i31:rust"},
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        commands = [json.loads(line) for line in calls.read_text().splitlines()]
        self.assertEqual(commands[1], ["buildx", "stop", "seggpt-local-i31"])
        builds = [call[call.index("-t") + 1] for call in commands if call[:2] == ["buildx", "build"]]
        self.assertEqual(builds, ["seggpt-local-i31:trivy"])
        self.assertIn("bake", [call[1] for call in commands if call[0] == "buildx"])

    def test_local_build_reuses_a_previously_baked_pair(self):
        work, calls, env = self.local_fixture()
        stage = work / "stage"
        stage.mkdir()
        (stage / "deployment-build.json").write_text("{}")
        result = subprocess.run(
            ["bash", SCRIPT, "--local", "build", stage],
            env={**env, "I31_TEST_BUILT": "seggpt-local-i31:trivy"},
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(any(json.loads(line)[:2] in (["buildx", "bake"], ["buildx", "build"])
                             for line in calls.read_text().splitlines()))

    def test_local_cleanup_checks_both_namespaces_and_preserves_artifacts(self):
        work, calls, env = self.local_fixture()
        stage = work / "stage"
        stage.mkdir()
        evidence = stage / "accuracy.json"
        evidence.write_text("{}")
        result = subprocess.run(
            ["bash", SCRIPT, "--local", "cleanup", stage],
            env={**env, "I31_TEST_BUILDERS": "1"},
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        commands = [json.loads(line) for line in calls.read_text().splitlines()]
        for tag in ("seggpt-local-i31:rust", "seggpt-i31-desktop:python"):
            self.assertIn(["image", "rm", tag], commands)
        self.assertNotIn(["image", "rm", "neighbor:latest"], commands)
        for builder in ("seggpt-local-i31", "seggpt-i31-desktop"):
            self.assertIn(["buildx", "rm", builder], commands)
        self.assertNotIn(["buildx", "rm", "neighbor"], commands)
        self.assertFalse(any("prune" in call for call in commands))
        self.assertIn("label=seggpt.local=i31", result.stdout)
        self.assertIn("label=seggpt.desktop=i31", result.stdout)
        self.assertEqual(evidence.read_text(), "{}")

    def test_local_scan_nices_trivy_and_uses_paired_deployment_python(self):
        work, calls, env = self.local_fixture()
        result = subprocess.run(
            ["bash", SCRIPT, "--local", "scan", work / "stage"], env=env,
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        commands = [json.loads(line) for line in calls.read_text().splitlines()]
        scan_calls = [call for call in commands if "seggpt-local-i31:trivy" in call]
        self.assertEqual(len(scan_calls), 4)
        for call in scan_calls:
            self.assertEqual(call[call.index("--entrypoint") + 1], "nice")
            self.assertEqual(call[call.index("seggpt-local-i31:trivy") + 1:][:3], ["-n", "10", "trivy"])
        self.assertEqual([call[-1] for call in commands if call[:2] == ["image", "save"]],
                         ["seggpt-local-i31:python", "seggpt-local-i31:rust"])

    def test_local_queue_waits_for_gpu_exit_then_runs_stages_in_order(self):
        self.assertTrue(QUEUE.is_file())
        work, _, env = self.local_fixture()
        scripts = work / "tools/attribution"
        scripts.mkdir(parents=True)
        shutil.copyfile(QUEUE, scripts / QUEUE.name)
        stage_calls = work / "stage-calls"
        (scripts / "stage1.sh").write_text(
            '#!/bin/bash\nprintf "%s\\n" "$2" >> "$I31_TEST_STAGES"\n'
        )
        status = work / ".cache/i31-desktop-run/measure.exit"
        status.parent.mkdir(parents=True)
        with subprocess.Popen(
            ["bash", scripts / QUEUE.name],
            env={**env, "I31_TEST_STAGES": str(stage_calls)},
            stdout=subprocess.DEVNULL,
        ) as child:
            try:
                with self.assertRaises(subprocess.TimeoutExpired):
                    child.wait(timeout=0.3)
                self.assertFalse(stage_calls.exists())
                status.write_text("0\n")
                self.assertEqual(child.wait(timeout=8), 0)
            finally:
                if child.poll() is None:
                    child.kill()
        self.assertEqual(stage_calls.read_text().splitlines(), ["build", "inventory", "scan", "cpu"])

    def test_full_queue_passes_one_open_lock_to_each_phase_in_order(self):
        sequence = SCRIPT.with_name("desktop-queue.sh")
        self.assertTrue(sequence.is_file())
        work, _, env = self.local_fixture()
        repo = work / "repo"
        scripts = repo / "tools/attribution"
        scripts.mkdir(parents=True)
        shutil.copyfile(sequence, scripts / sequence.name)
        stages = work / "stages"
        fake = """#!/bin/bash
set -e
lock="$PWD/.cache/i31-desktop.lock"
test "/proc/self/fd/$SEGGPT_I31_LOCK_FD" -ef "$lock"
if flock -n "$lock" true; then exit 3; fi
printf '%s\n' "$*" >> "$I31_TEST_STAGES"
"""
        python = work / "python3"
        python.write_text(fake)
        python.chmod(0o755)
        (scripts / QUEUE.name).write_text(fake)
        for path in ("data/testset", "output/onnx", ".cache/i31-desktop-run/contexts"):
            (work / path).mkdir(parents=True, exist_ok=True)
        result = subprocess.run(
            ["bash", scripts / sequence.name],
            env={**env, "I31_TEST_STAGES": str(stages)},
            capture_output=True, text=True, timeout=5,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        steps = stages.read_text().splitlines()
        self.assertEqual(len(steps), 3)
        self.assertTrue(steps[0].startswith("-m tools.attribution.desktop "))
        self.assertIn("--resume", steps[0])
        self.assertEqual(steps[1], "phases")
        self.assertTrue(steps[2].startswith("-m tools.attribution.supplement_driver "))

        (repo / ".cache/i31-sequence/gpu-resume.exit").write_text("0\n")
        stages.write_text("")
        result = subprocess.run(
            ["bash", scripts / sequence.name, "--resume-after-gpu"],
            env={**env, "I31_TEST_STAGES": str(stages)},
            capture_output=True, text=True, timeout=5,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        resumed = stages.read_text().splitlines()
        self.assertEqual(len(resumed), 3)
        self.assertEqual(resumed[0], "phases")
        self.assertTrue(resumed[1].startswith("-m tools.attribution.supplement_driver "))
        self.assertTrue(resumed[2].startswith("-m tools.attribution.retest "))
        self.assertIn("supplement.exit", resumed[2])

        stages.write_text("")
        result = subprocess.run(
            ["bash", scripts / sequence.name, "--resume-retest"],
            env={**env, "I31_TEST_STAGES": str(stages)},
            capture_output=True, text=True, timeout=5,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        only_retest, = stages.read_text().splitlines()
        self.assertTrue(only_retest.startswith("-m tools.attribution.retest "))
        self.assertIn("--rust-binary", only_retest)

    def test_local_queue_checks_artifacts_before_skipping_successful_phase(self):
        work, _, env = self.local_fixture()
        scripts = work / "tools/attribution"
        scripts.mkdir(parents=True)
        shutil.copyfile(QUEUE, scripts / QUEUE.name)
        stage_calls = work / "stage-calls"
        (scripts / "stage1.sh").write_text(
            '#!/bin/bash\nprintf "%s\\n" "$2" >> "$I31_TEST_STAGES"\n'
        )
        track = work / ".cache/i31-local-stage1"
        output = track / "output"
        output.mkdir(parents=True)
        (track / "build.exit").write_text("0\n")
        (track / "cpu.exit").write_text("0\n")
        (track / "scan.exit").write_text("0\n")
        (output / "accuracy.json").write_text('{"accuracy_passed": 36}')
        result = subprocess.run(
            ["bash", scripts / QUEUE.name, "phases"],
            env={**env, "I31_TEST_STAGES": str(stage_calls)},
            capture_output=True, text=True, timeout=5,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(stage_calls.read_text().splitlines(), ["build", "inventory", "scan"])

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
