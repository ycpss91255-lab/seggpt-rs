"""Measure paired process startup with ordered decode and observed file-cache state."""
import argparse
import ctypes
import mmap
import os
from pathlib import Path
import stat
import subprocess
import sys


def prepare(session, trim, decode):
    loaded = session()
    trim()
    return loaded, decode()


def plan(cache):
    if cache not in {"warm", "cold"}:
        raise ValueError(cache)
    from tools.attribution import desktop

    return [desktop.Run(language, "cuda", 1, repeat)
            for repeat in range(1, 11)
            for language in (("python", "rust") if repeat % 2 else ("rust", "python"))]


def residency(path):
    page = os.sysconf("SC_PAGE_SIZE")
    with path.open("rb") as stream:
        length = os.fstat(stream.fileno()).st_size
        if not length:
            return 0, 0
        count = (length + page - 1) // page
        with mmap.mmap(stream.fileno(), length, access=mmap.ACCESS_COPY) as mapping:
            address = ctypes.addressof(ctypes.c_char.from_buffer(mapping))
            vector = (ctypes.c_ubyte * count)()
            libc = ctypes.CDLL(None, use_errno=True)
            libc.mincore.argtypes = [ctypes.c_void_p, ctypes.c_size_t,
                                     ctypes.POINTER(ctypes.c_ubyte)]
            if libc.mincore(address, length, vector) != 0:
                raise OSError(ctypes.get_errno(), "mincore failed")
            return sum(value & 1 for value in vector), count


INPUTS = ("model", "target", "reference", "mask")


def verified(state, cache):
    return (set(state) == set(INPUTS) and cache in {"warm", "cold"}
            and all(total > 0 and resident == (total if cache == "warm" else 0)
                    for resident, total in state.values()))


def cache_state(paths, cache):
    if cache not in {"warm", "cold"}:
        raise ValueError(cache)
    for path in paths:
        with path.open("rb") as stream:
            if cache == "warm":
                while stream.read(8 * 1024 * 1024):
                    pass
            else:
                info = os.fstat(stream.fileno())
                uid = os.geteuid()
                if not uid or info.st_uid != uid or not stat.S_ISREG(info.st_mode):
                    raise PermissionError("只允許非 root 使用者對自有一般檔案提出快取建議")
                os.posix_fadvise(stream.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
    # 所有輸入處理完才核對，避免同名影像互相覆蓋。
    return {key: residency(path) for key, path in zip(INPUTS, paths, strict=True)}


def python_worker():
    from tools.attribution import inference, memory
    from tools.onnx_export import common
    import onnxruntime as ort

    case, = inference.select_cases(common.cases(), 1)
    path, providers = inference.session_config(Path("/models"), 1, "cuda")
    options = ort.SessionOptions()
    options.add_session_config_entry("session.disable_cpu_ep_fallback", "1")
    memory.first_inference(
        lambda: prepare(lambda: inference.create_session(ort, path, providers, options),
                        memory.trim_glibc, lambda: common.load(case)),
        lambda loaded: inference.predict(common, *loaded),
        trim=lambda: None,
    )


def main():
    if "--worker" in sys.argv:
        python_worker()
        return
    from tools.attribution import desktop

    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("data", "models", "output", "rust-binary"):
        parser.add_argument(f"--{name}", required=True, type=lambda path: Path(path).resolve())
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    # The sweep uses the first target and first reference plus its mask.
    import json
    metadata = args.data / "testset" / "cases.json"
    case = json.loads(metadata.read_text())[0]
    reference = case["refs"][0]
    files = [args.models / "seggpt_n1.onnx",
             *(metadata.parent / name for name in (case["target"], reference["image"], reference["mask"]))]
    for cache in ("warm", "cold"):
        for step in plan(cache):
            target = args.output / cache / step.name
            if (target / "result.json").is_file():
                old = json.loads((target / "result.json").read_text())
                if verified(old.get("file_cache_residency", {}), cache) and desktop.completed_result(old):
                    continue

            def work():
                if target.exists():
                    desktop.archive_cell([target], "incomplete-cache-evidence")
                target.mkdir(parents=True)
                command = desktop.command(step, args.data, args.models, args.models, target,
                                          nice=True, timed=True, rust_binary=args.rust_binary)
                command[2:2] = ["--label", "seggpt.local=i31"]
                if step.language == "python":
                    command[2:2] = ["-v", f"{Path(__file__).resolve()}:/round2_m7.py:ro"]
                    module = command.index("-m")
                    command[module:] = ["/round2_m7.py", "--worker"]
                else:
                    command[2:2] = ["-e", "SEGGPT_MEMORY_EXPERIMENT=trim"]

                def pid():
                    return int(subprocess.check_output([
                        "docker", "inspect", "--format", "{{.State.Pid}}", step.name,
                    ], text=True, timeout=10))

                try:
                    state = cache_state(files, cache)
                except (OSError, AttributeError) as error:
                    if cache == "warm":
                        raise
                    desktop.write_json(args.output / "cold-unavailable.json", {"reason": type(error).__name__, "step": step.name})
                    return False
                if not verified(state, cache):
                    if cache == "warm":
                        raise RuntimeError("warm file-cache residency was not verified")
                    desktop.write_json(args.output / "cold-unavailable.json", {"residency": state, "step": step.name})
                    return False
                with (target / "container.log").open("w") as log:
                    with desktop.watched(command, seconds=630) as (cmd, _):
                        result = desktop.measure(cmd, timeout=600, resolve_pid=pid, stderr=log)
                if not desktop.completed_result(result):
                    raise ValueError("冷啟動計時或 RSS 不完整")
                result["file_cache_residency"] = state
                desktop.write_json(target / "result.json", result)
                return True

            if not desktop.run_cell(750, work, retry=lambda: desktop.archive_cell([target], "window")):
                break
        else:
            if cache == "cold":
                (args.output / "cold-unavailable.json").unlink(missing_ok=True)


if __name__ == "__main__":
    main()
