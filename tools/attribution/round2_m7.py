"""Measure paired process startup with ordered decode and observed file-cache state."""
import argparse
import ctypes
from math import isfinite
import mmap
import os
from pathlib import Path
import stat
import subprocess
import sys
from time import monotonic


STAGES = ("process_start", "imports_done", "session_done", "decode_start",
          "decode_done", "infer_start", "first_done")


def startup_marks(start, lines):
    marks = {"process_start": start}
    for line in lines:
        if line.startswith("M7 "):
            _, name, stamp = line.split()
            if name in marks:
                raise ValueError(f"M7 重複打點 {name}")
            marks[name] = float(stamp)
    if tuple(marks) != STAGES:
        raise ValueError("M7 啟動打點缺漏或順序錯誤")
    check_marks(marks)
    return marks


def check_marks(marks):
    if not isinstance(marks, dict) or set(marks) != set(STAGES):
        raise ValueError("M7 啟動打點缺漏")
    times = [marks[key] for key in STAGES]
    if (not all(isfinite(t) and t > 0 for t in times)
            or times != sorted(times)):
        raise ValueError("M7 啟動打點缺漏或順序錯誤")


def durations(marks):
    """以 worker 單調時鐘計算，排除 IDLE 到收到 RUN 的等待。"""
    names = ("imports", "session_setup", "trim", "decode", "sampler_pause", "first_inference")
    parts = {name: marks[end] - marks[start]
             for name, start, end in zip(names, STAGES[:-1], STAGES[1:], strict=True)}
    active = parts["imports"] + parts["session_setup"] + parts["trim"] + parts["first_inference"]
    return {**parts, "including_decode": active + parts["decode"], "excluding_decode": active}


def mark(stage):
    print(f"M7 {stage} {monotonic():.9f}", file=sys.stderr, flush=True)


def prepare(session, trim, decode, record=lambda stage: None):
    loaded = session()
    record("session_done")
    trim()
    record("decode_start")
    images = decode()
    record("decode_done")
    return loaded, images


def measure_python(session, decode, predict, record=mark):
    from tools.attribution import memory

    mask = None

    def infer(loaded):
        nonlocal mask
        record("infer_start")
        mask = predict(*loaded)
        record("first_done")

    memory.first_inference(lambda: prepare(session, memory.trim_glibc, decode, record),
                           infer, trim=lambda: None)
    return mask


def verify_masks(standard, minimal):
    data = standard.read_bytes()
    header, _, pixels = data.partition(b"\n")
    height, width = map(int, header.split())
    if height <= 0 or width <= 0 or len(pixels) != height * width or data != minimal.read_bytes():
        raise ValueError("M7 標準組與精簡組遮罩不完整或不一致")


def plan(cache):
    if cache not in {"warm", "cold"}:
        raise ValueError(cache)
    from tools.attribution import desktop

    return [desktop.Run(language, "cuda", 1, repeat)
            for repeat in range(1, 11)
            for language in (("python", "rust") if repeat % 2 else ("rust", "python"))]


def runs(cache):
    steps = plan(cache)
    for index in range(0, len(steps), 2):
        variants = ("standard", "minimal") if index % 4 == 0 else ("minimal", "standard")
        for variant in variants:
            for step in steps[index:index + 2]:
                yield variant, step


def worker_args(variant):
    script = {"standard": "/round2_m7.py", "minimal": "/round2_m7_minimal.py"}[variant]
    return [script, "--worker"]


def profile_command(command):
    index = command.index("python3") + 1
    return [*command[:index], "-X", "importtime", *command[index:], "--imports-only"]


def top_imports(lines):
    rows = []
    for line in lines:
        if not line.startswith("import time:"):
            continue
        fields = line.removeprefix("import time:").split("|", 2)
        if len(fields) == 3 and fields[0].strip().isdigit() and fields[1].strip().isdigit():
            rows.append({"module": fields[2].strip(), "self_us": int(fields[0]),
                         "cumulative_us": int(fields[1])})
    if not rows:
        raise ValueError("缺少 M7 importtime 紀錄")
    return sorted(rows, key=lambda row: row["self_us"], reverse=True)[:10]


def worker_command(args, step, target, variant):
    from tools.attribution import desktop

    command = desktop.command(step, args.data, args.models, args.models, target,
                              nice=True, timed=True, rust_binary=args.rust_binary)
    command[2:2] = ["--label", "seggpt.local=i31"]
    if step.language == "python":
        worker = worker_args(variant)
        script = Path(__file__).resolve().with_name(Path(worker[0]).name)
        command[2:2] = ["-v", f"{script}:{worker[0]}:ro"]
        command[command.index("-m"):] = worker
    else:
        command[2:2] = ["-e", "SEGGPT_MEMORY_EXPERIMENT=trim", "-e", "SEGGPT_M7=1"]
    return command


def profile_imports(args):
    """所有計時完成後才啟動獨立程序，依模組自身耗時排序，避免重複計入相依模組。"""
    from tools.attribution import desktop

    summary = {}
    step = desktop.Run("python", "cuda", 1, 1)
    for variant in ("standard", "minimal"):
        target = args.output / "importtime" / variant
        target.mkdir(parents=True, exist_ok=True)
        command = profile_command(worker_command(args, step, target, variant))
        path = target / "importtime.log"
        with path.open("w") as log:
            desktop.run_container(command, timeout=120, check=True, stderr=log)
        summary[variant] = top_imports(path.read_text(errors="replace").splitlines())
    desktop.write_json(args.output / "summary.json", {"top_imports_by_self_us": summary})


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


def input_files(models, data, case):
    ref = case["refs"][0]
    paths = []
    for root, name in ((models, "seggpt_n1.onnx"), (data, case["target"]),
                       (data, ref["image"]), (data, ref["mask"])):
        path = (root / name).resolve()
        if Path(name).is_absolute() or not path.is_relative_to(root.resolve()):
            raise ValueError("M7 快取輸入超出模型或測試資料目錄")
        paths.append(path)
    return paths


def verified(state, cache):
    if not isinstance(state, dict) or set(state) != set(INPUTS) or cache not in {"warm", "cold"}:
        return False
    for item in state.values():
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            return False
        resident, total = item
        if type(total) is not int or type(resident) is not int or total <= 0:
            return False
        if resident != (total if cache == "warm" else 0):
            return False
    return True


def reusable(result, cache, variant):
    from tools.attribution import desktop

    try:
        if (not isinstance(result, dict) or result.get("import_variant") != variant
                or not verified(result.get("file_cache_residency"), cache)):
            return False
        marks = result["startup_monotonic_seconds"]
        check_marks(marks)
        return (result["startup_seconds"] == durations(marks)
                and "warmup" not in result and desktop.completed_result(result))
    except (KeyError, TypeError, ValueError):
        return False


def cache_state(paths, cache):
    from contextlib import ExitStack

    if cache not in {"warm", "cold"}:
        raise ValueError(cache)
    with ExitStack() as stack:
        streams = [stack.enter_context(path.open("rb")) for path in paths]
        if cache == "cold":
            # 全部檔案通過檢查後才對相同的 fd 提出建議。
            for stream in streams:
                info = os.fstat(stream.fileno())
                uid = os.geteuid()
                if not uid or info.st_uid != uid or not stat.S_ISREG(info.st_mode):
                    raise PermissionError("只允許非 root 使用者對自有一般檔案提出快取建議")
            for stream in streams:
                os.posix_fadvise(stream.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
        else:
            for stream in streams:
                while stream.read(8 * 1024 * 1024):
                    pass
    # 所有輸入處理完才核對，避免同名影像互相覆蓋。
    return {key: residency(path) for key, path in zip(INPUTS, paths, strict=True)}


def python_worker():
    from tools.attribution import inference, memory
    from tools.onnx_export import common
    import onnxruntime as ort

    if "--imports-only" in sys.argv:
        return
    mark("imports_done")
    case, = inference.select_cases(common.cases(), 1)
    path, providers = inference.session_config(Path("/models"), 1, "cuda")
    options = ort.SessionOptions()
    options.add_session_config_entry("session.disable_cpu_ep_fallback", "1")
    mask = measure_python(lambda: inference.create_session(ort, path, providers, options),
                          lambda: common.load(case),
                          lambda session, images: inference.predict(common, session, images)[0])
    with open("/output/m7.mask", "wb") as stream:
        stream.write(f"{mask.shape[0]} {mask.shape[1]}\n".encode())
        stream.write(mask.tobytes())


def main():
    if "--worker" in sys.argv:
        python_worker()
        return
    from tools.attribution import desktop
    from tools.deploy_quant.measure import process_start

    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("data", "models", "output", "rust-binary"):
        parser.add_argument(f"--{name}", required=True, type=lambda path: Path(path).resolve())
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    # The sweep uses the first target and first reference plus its mask.
    import json
    metadata = args.data / "testset" / "cases.json"
    case = json.loads(metadata.read_text())[0]
    files = input_files(args.models, metadata.parent, case)
    for cache in ("warm", "cold"):
        for variant, step in runs(cache):
            target = args.output / cache / variant / step.name
            if (target / "result.json").is_file():
                try:
                    old = json.loads((target / "result.json").read_text())
                except (json.JSONDecodeError, UnicodeDecodeError):
                    old = None
                if (reusable(old, cache, variant)
                        and (step.language != "python" or (target / "m7.mask").is_file())):
                    continue

            def work():
                if target.exists():
                    desktop.archive_cell([target], "incomplete-cache-evidence")
                target.mkdir(parents=True)
                command = worker_command(args, step, target, variant)
                launched = None

                def pid():
                    nonlocal launched
                    worker = int(subprocess.check_output([
                        "docker", "inspect", "--format", "{{.State.Pid}}", step.name,
                    ], text=True, timeout=10))
                    launched = process_start(worker)
                    return worker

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
                with (target / "container.log").open(errors="replace") as log:
                    result["startup_monotonic_seconds"] = startup_marks(launched, log)
                result["startup_seconds"] = durations(result["startup_monotonic_seconds"])
                result["import_variant"] = variant
                result["file_cache_residency"] = state
                desktop.write_json(target / "result.json", result)
                return True

            if not desktop.run_cell(750, work, retry=lambda: desktop.archive_cell([target], "window")):
                break
        else:
            for step in plan(cache):
                if step.language == "python":
                    verify_masks(args.output / cache / "standard" / step.name / "m7.mask",
                                 args.output / cache / "minimal" / step.name / "m7.mask")
            if cache == "cold":
                (args.output / "cold-unavailable.json").unlink(missing_ok=True)
    desktop.run_cell(330, lambda: profile_imports(args))


if __name__ == "__main__":
    main()
