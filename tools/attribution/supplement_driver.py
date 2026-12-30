"""在共用桌機鎖內循序執行 Python 引擎與載入策略配對。"""
import argparse
from dataclasses import dataclass
from pathlib import Path
import shlex
import subprocess
import sys

from tools.attribution import desktop


IMAGE = "seggpt-i31-desktop:python"
PREFIX = "seggpt-local-i31-supplement"
PYTHON_PATH = "/repo:/repo/tools/onnx_export:/opt/python:/deps/torch:/deps/aux"
COMPARISONS = {
    "engine": (("eager", "trim"), ("cuda", "trim")),
    "allocator": (("cuda", "baseline"), ("cuda", "trim")),
    "external": (("cuda", "baseline"), ("external-default", "baseline")),
    "external-direct": (("cuda", "baseline"), ("external-direct", "baseline")),
    "tensorrt": (("tensorrt-cache", "trim"), ("tensorrt-context", "trim")),
}


@dataclass(frozen=True)
class Run:
    comparison: str
    configuration: str
    allocator: str
    n: int
    round: int

    @property
    def name(self):
        return f"{PREFIX}-{self.comparison}-{self.configuration}-{self.allocator}-n{self.n}-r{self.round}"


def plan():
    return [
        Run(comparison, configuration, allocator, n, repeat)
        for repeat in range(4)
        for n in (1, 2)
        for comparison, pair in COMPARISONS.items()
        for configuration, allocator in (pair if repeat % 2 == 0 else reversed(pair))
    ]


def command(step, workspace, contexts, output, destination):
    args = desktop.container(step.name)
    args[args.index("--label") + 1] = "seggpt.local=i31"
    args.extend([
        "-v", f"{desktop.ROOT}:/repo:ro", "-v", f"{workspace / 'data'}:/ws/data:ro",
        "-v", f"{workspace / 'model'}:/model:ro", "-v", f"{workspace / 'output/onnx'}:/models:ro",
        "-v", f"{output / 'dependencies'}:/deps:ro", "-v", f"{output / 'external'}:/external:ro",
        "-v", f"{contexts}:/contexts:ro", "-v", f"{destination}:/output",
        "-e", "SEGGPT_WORKSPACE=/ws", "-e", "SEGGPT_CHECKPOINT=/model/seggpt_vit_large.pth",
        "-e", "NVIDIA_TF32_OVERRIDE=0", "-e", f"PYTHONPATH={PYTHON_PATH}",
        "-w", "/contexts",
    ])
    if step.configuration == "eager":
        args.extend(["-e", "LD_LIBRARY_PATH=/usr/lib/wsl/lib"])
    if step.round:
        args.append("-i")
    models = "/external" if step.configuration.startswith("external-") else "/models"
    if step.configuration == "tensorrt-context":
        models = "/contexts"
    return args + [
        "--entrypoint", "nice", IMAGE, "-n", "10", "python3", "-m", "tools.attribution.supplement",
        "--models", models, "--configuration", step.configuration, "--allocator", step.allocator,
        "--n", str(step.n),
    ] + (["--measure"] if step.round else ["--output", "/output"])


def preparation_command(workspace, output):
    return [
        "docker", "run", "--rm", "--runtime", "runc", "--name", f"{PREFIX}-prepare",
        "--label", "seggpt.local=i31", "-v", f"{desktop.ROOT}:/repo:ro",
        "-v", f"{workspace / 'output/onnx'}:/models:ro", "-v", f"{output}:/work",
        "--entrypoint", "nice", IMAGE, "-n", "10", "bash", "-euc", """
pip_wheel=/work/dependencies/pip-25.1.1-py3-none-any.whl
export PYTHONPATH="$pip_wheel:/opt/python"
pip=(python3 -m pip --disable-pip-version-check install --no-cache-dir)
"${pip[@]}" --target /work/dependencies/torch \
    --index-url https://download.pytorch.org/whl/cu128 torch==2.7.1 torchvision==0.22.1
"${pip[@]}" --target /work/dependencies/aux \
    onnx==1.19.1 PyYAML==6.0.2 huggingface-hub safetensors
"${pip[@]}" --target /work/dependencies/aux --no-deps timm==0.9.7
export PYTHONPATH=/repo:/opt/python:/work/dependencies/aux
python3 -m tools.rust_memory.externalize /models /work/external
""",
    ]


def prepare(workspace, output):
    status = output / "preparation.json"
    if status.is_file():
        return
    dependencies = output / "dependencies"
    dependencies.mkdir(exist_ok=True)
    with (output / "preparation.log").open("a") as log:
        subprocess.run([
            sys.executable, "-m", "pip", "download", "--no-cache-dir", "--no-deps",
            "--dest", str(dependencies), "pip==25.1.1",
        ], check=True, stdout=log, stderr=subprocess.STDOUT)
        with desktop.monitor(f"{PREFIX}-prepare", start_gib=8, budget=3690,
                             command=preparation_command(workspace, output)) as (observations, cmd):
            subprocess.run(cmd, check=True,
                           stdout=log, stderr=subprocess.STDOUT, timeout=3600)
    desktop.write_json(status, {"host_samples": observations})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("workspace", "contexts", "output"):
        parser.add_argument(f"--{key}", required=True, type=lambda path: Path(path).resolve())
    parser.add_argument("--run", action="store_true")
    args = parser.parse_args()
    if not args.output.is_relative_to(args.workspace):
        parser.error("補測產物須位於工作區內")
    steps = [(step, args.output / step.name) for step in plan()]
    if not args.run:
        print(shlex.join(preparation_command(args.workspace, args.output)))
        for step, destination in steps:
            print(shlex.join(command(step, args.workspace, args.contexts, args.output, destination)))
        return
    args.output.mkdir(parents=True, exist_ok=True)
    prepare(args.workspace, args.output)
    for step, destination in steps:
        desktop.run_measurement(
            step, command(step, args.workspace, args.contexts, args.output, destination),
            destination, resume=True,
        )


if __name__ == "__main__":
    main()
