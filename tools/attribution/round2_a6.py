"""Record the effective ORT session logs, profiles, library hashes and cache evidence."""
import argparse
import json
from pathlib import Path
import re
import subprocess

from tools.attribution import desktop, round2_ort_profile, round2_trt_diagnostic


CAPTURE = r'''
"$@" &
worker=$!
while kill -0 "$worker" 2>/dev/null; do
    awk '$6 ~ /\/(lib(onnxruntime|nvinfer|nvonnxparser|cuda|cublas|cudnn|cufft|curand|nvrtc|nvJitLink)|onnxruntime_pybind11_state)[^/]*\.so/ {print $6}' \
        "/proc/$worker/maps" >> /output/runtime-paths.txt 2>/dev/null || :
    sleep 0.2
done
wait "$worker"
sort -u /output/runtime-paths.txt | while IFS= read -r path; do sha256sum -- "$path"; done \
    > /output/runtime-sha256.txt
test -s /output/runtime-sha256.txt
'''


def plan():
    return [(language, phase)
            for phase in ("context", "cache-seed", "cache-reuse")
            for language in ("python", "rust")]


def evidence(log):
    lines = log.splitlines()
    return {
        "options": [line for line in lines if "Session Options {" in line or "ORT provider options:" in line],
        "cache_load": [line for line in lines if re.search(
            r"engine.{0,90}(?:loaded|deserialized).{0,30}(?:disk|cache|file)|"
            r"(?:deserialize|load)(?:d|ing)?.{0,90}engine.{0,30}(?:disk|cache|file)", line, re.I)],
        "engine_build": [line for line in lines if re.search(
            r"(?:building|built).{0,80}(?:TensorRT|engine)|(?:engine|TensorRT).{0,80}build time", line, re.I)],
    }


def command(language, phase, data, models, contexts, destination, rust_binary, cache):
    step = desktop.Run(language, "tensorrt-context", 1, 0)
    args = round2_trt_diagnostic.command(step, data, models, contexts, destination, rust_binary)
    if phase != "context":
        args[2:2] = ["-v", f"{models}:/models:ro", "-v", f"{cache}:/audit-cache",
                     "-e", "SEGGPT_I31_AUDIT_CACHE=/audit-cache"]
        key = "--models" if language == "python" else "--model-dir"
        args[args.index(key) + 1] = "/models"
        if language == "rust":
            args[args.index("--ep") + 1] = "tensorrt"
            args.extend(["--engine-cache", "/audit-cache"])
    # Keep bash and the audited process in the same container and nice group.
    index = args.index("-n")
    args[index + 2:index + 2] = ["bash", "-euc", CAPTURE, "ort-audit"]
    return args


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("data", "models", "contexts", "output", "rust-binary"):
        parser.add_argument(f"--{name}", required=True, type=lambda path: Path(path).resolve())
    args = parser.parse_args()
    for language, phase in plan():
        target = args.output / language / phase
        if (target / "audit.json").is_file():
            continue

        def work():
            target.mkdir(parents=True, exist_ok=True)
            cache = args.output / language / "engine-cache"
            cache.mkdir(exist_ok=True)
            before = sorted(str(path.relative_to(cache)) for path in cache.rglob("*.engine"))
            if phase == "cache-reuse" and not before:
                raise RuntimeError(f"{language}: no seed engine available for cache reuse")
            log_path = target / "container.log"
            with log_path.open("w") as log:
                desktop.run_container(command(language, phase, args.data, args.models, args.contexts,
                                       target, args.rust_binary, cache),
                               stdout=log, stderr=subprocess.STDOUT, check=True, timeout=1800)
            profile = max(target.glob("ort-profile*.json"), key=lambda path: path.stat().st_mtime)
            result = evidence(log_path.read_text())
            result.update(round2_ort_profile.summarize(json.loads(profile.read_text())))
            result.update(cache_files_before=before,
                          cache_files_after=sorted(str(path.relative_to(cache))
                                                   for path in cache.rglob("*.engine")))
            desktop.write_json(target / "audit.json", result)

        desktop.run_cell(1890, work, retry=lambda: desktop.archive_cell([target], "window"))


if __name__ == "__main__":
    main()
