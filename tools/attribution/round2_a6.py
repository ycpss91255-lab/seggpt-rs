"""Record the effective ORT session logs, profiles, library hashes and cache evidence."""
import argparse
from contextlib import contextmanager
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


def settings(lines):
    text = "\n".join(lines)
    values = {}
    for key, pattern in {
        "cpu_arena": r"enable_cpu_mem_arena",
        "graph_optimization": r"graph_optimization_level",
        "intra": r"intra_op_param[^}]*?thread_pool_size",
        "inter": r"inter_op_param[^}]*?thread_pool_size",
    }.items():
        match = re.search(pattern + r"\s*:\s*(\d+)", text)
        values[key] = int(match[1]) if match else None
    return values


def cache_status(phase, loads, builds, read):
    if phase == "cache-seed":
        return "seed"
    if builds:
        return "rebuilt"
    if loads:
        return "loaded"
    if read:
        return "context-read" if phase == "context" else "cache-read"
    return "unverified"


@contextmanager
def engine_reads(paths):
    # 不改原檔時間。relatime 或 noatime 未更新時，不藉檔案存在推論命中。
    before = {path: path.stat() for path in paths}
    observed = {}
    yield observed
    for path, start in before.items():
        if not path.is_file():
            continue
        end = path.stat()
        if (start.st_ino == end.st_ino and start.st_mtime_ns == end.st_mtime_ns
                and end.st_atime_ns > start.st_atime_ns):
            observed[path.name] = [start.st_atime_ns, end.st_atime_ns]


def evidence(log):
    lines = log.splitlines()
    return {
        "options": [line for line in lines if "Session Options {" in line or "ORT provider options:" in line],
        "cache_load": [line for line in lines if not re.search(
            r"fail|error|cannot|unable|not |miss|invalid", line, re.I) and re.search(
            r"engine.{0,90}(?:loaded|deserialized).{0,30}(?:disk|cache|file)|"
            r"(?:deserialized|loaded).{0,90}engine.{0,30}(?:disk|cache|file)", line, re.I)],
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


def context_engines(contexts):
    # Jetson 的 EPContext 連到 /ws/cache 的 engine；主機端直接看實體檔案的 atime。
    if desktop.HOST == "jetson":
        return sorted((desktop.jetson_host.WORKSPACE / "cache/engines/n1").glob("*.engine"))
    return sorted((contexts / "engines").glob("seggpt_n1_*.engine"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("data", "models", "contexts", "output", "rust-binary"):
        parser.add_argument(f"--{name}", required=True, type=lambda path: Path(path).resolve())
    args = parser.parse_args()
    for language, phase in plan():
        target = args.output / language / phase
        if (target / "audit.json").is_file():
            previous = json.loads((target / "audit.json").read_text())
            if previous.get("assignments") and previous.get("settings") and previous.get("libraries"):
                continue

        def work():
            cache = target.parent / "engine-cache"
            stale = [target]
            if phase == "cache-seed":
                stale.extend([cache, target.parent / "cache-reuse"])
            if any(path.exists() for path in stale):
                desktop.archive_cell(stale, "incomplete-audit")
            target.mkdir(parents=True)
            cache.mkdir(exist_ok=True)
            before = sorted(str(path.relative_to(cache)) for path in cache.rglob("*.engine"))
            if phase == "cache-reuse" and not before:
                raise RuntimeError(f"{language}: no seed engine available for cache reuse")
            log_path = target / "container.log"
            paths = (context_engines(args.contexts)
                     if phase == "context" else [cache / path for path in before])
            with engine_reads(paths) as reads, log_path.open("w") as log:
                desktop.run_container(command(language, phase, args.data, args.models, args.contexts,
                                       target, args.rust_binary, cache),
                               stdout=log, stderr=subprocess.STDOUT, check=True, timeout=1800)
            profile = max(target.glob("ort-profile*.json"), key=lambda path: path.stat().st_mtime)
            result = evidence(log_path.read_text())
            result.update(round2_ort_profile.summarize(json.loads(profile.read_text())))
            libraries = {}
            for line in (target / "runtime-sha256.txt").read_text().splitlines():
                digest, path = line.split(maxsplit=1)
                if not re.fullmatch("[0-9a-f]{64}", digest):
                    raise ValueError("原生函式庫雜湊不完整")
                libraries[path] = digest
            if not libraries:
                raise ValueError("缺少實際載入的原生函式庫")
            result.update(settings=settings(result["options"]), libraries=libraries,
                          engine_atime_ns=reads, cache_status=cache_status(
                              phase, result["cache_load"], result["engine_build"], bool(reads)),
                          cache_files_before=before,
                          cache_files_after=sorted(str(path.relative_to(cache))
                                                   for path in cache.rglob("*.engine")))
            desktop.write_json(target / "audit.json", result)

        desktop.run_cell(1890, work, retry=lambda: desktop.archive_cell([target], "window"))


if __name__ == "__main__":
    main()
