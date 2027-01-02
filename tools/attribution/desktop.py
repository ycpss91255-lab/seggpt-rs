"""產生並依序執行桌機的成對量測。預設只輸出命令。"""
import argparse
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from datetime import date, datetime, time as daytime, timedelta
from zoneinfo import ZoneInfo
import fcntl
import json
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
from uuid import uuid4
from threading import Event, Thread
from time import monotonic, sleep, time

from tools.attribution import jetson_host
from tools.attribution.cpu_usage import Counters
from tools.attribution.sampling import latency, load_summary
from tools.deploy_quant.measure import inference_window, measure


EPS = ("cuda", "cuda-tf32", "tensorrt-context")
COUNTS = (1, 2, 4, 8)
GIB_KIB = 1024**2
ROOT = Path(__file__).resolve().parents[2]
LOCK = ROOT / ".cache/i31-desktop.lock"
GPU_SAMPLE_PERIOD_MS = 50


class HostMemoryPressure(RuntimeError):
    pass


@dataclass(frozen=True)
class Run:
    language: str
    ep: str
    n: int
    round: int

    @property
    def name(self):
        return f"seggpt-i31-desktop-{self.language}-{self.ep}-n{self.n}-r{self.round}"


def plan():
    return [
        Run(language, ep, n, repeat)
        for repeat in range(4)
        for n in COUNTS
        for ep in EPS
        for language in (("python", "rust") if repeat % 2 == 0 else ("rust", "python"))
    ]


def container(name):
    if HOST == "jetson":
        return jetson_host.container(name)
    return [
        "docker", "run", "--rm", "--runtime", "runc", "--name", name,
        "--device", "/dev/dxg", "-v", "/usr/lib/wsl:/usr/lib/wsl:ro",
        "--network", "none", "--label", "seggpt.desktop=i31",
    ]


def program(step, model_dir):
    if step.language == "python":
        args = ["--models", model_dir, "--ep", step.ep, "--sweep", str(step.n)]
        if step.round:
            return args + ["--measure-case", f"sweep-n{step.n}"]
    else:
        args = ["--model-dir", model_dir, "--ep", step.ep, "--sweep", "--n", str(step.n)]
        if step.round:
            return args + ["--measure", "--output", "/output"]
    return args + ["--warmup", "5", "--samples", "100", "--output", "/output"]


def jetson_command(step, data, models, contexts, output, *, nice, timed, rust_binary):
    args = jetson_host.container(step.name)
    args.extend(["-v", f"{data}:/ws/data:ro", "-v", f"{output}:/output",
                 "-e", "SEGGPT_WORKSPACE=/ws", "-e", "SEGGPT_OUTPUT=/output"])
    model_dir = "/models"
    if step.ep == "tensorrt-context":
        model_dir = "/contexts"
        args.extend(["-v", f"{contexts}:/contexts:ro", "-w", model_dir, "-e", "NVIDIA_TF32_OVERRIDE=0",
                     # EPContext 與 engine 是指向 /ws/cache 的絕對 symlink。
                     "-v", f"{jetson_host.WORKSPACE}/cache:/ws/cache:ro"])
    else:
        args.extend(["-v", f"{models}:/models:ro"])
    if step.round:
        args.append("-i")
    if timed:
        args.extend(["-e", "SEGGPT_I31_TIMED=1"])
    if step.language == "python":
        args.extend(["-v", f"{ROOT}:/app:ro", "-e", "PYTHONPATH=/app"])
        executable = ["python3", "-m", "tools.attribution.inference"]
    else:
        if rust_binary is None:
            raise ValueError("Jetson 須提供以 jetson feature 建置的 Rust binary")
        args.extend(["-v", f"{rust_binary}:/usr/local/bin/seggpt_rs:ro"])
        executable = ["seggpt_rs"]
    args.extend(["--entrypoint", "env", jetson_host.IMAGE])
    # 映像以 NVIDIA_TF32_OVERRIDE=0 全域關閉 TF32（同 #35）；只有 TF32 格解除。
    if step.ep == "cuda-tf32":
        args.extend(["-u", "NVIDIA_TF32_OVERRIDE"])
    if nice:
        args.extend(["nice", "-n", "10"])
    return args + executable + program(step, model_dir)


def command(step, data, models, contexts, output, *, nice=False, timed=False, rust_binary=None):
    if HOST == "jetson":
        return jetson_command(step, data, models, contexts, output, nice=nice, timed=timed,
                              rust_binary=rust_binary)
    args = container(step.name)
    args.extend(["-v", f"{data}:/ws/data:ro", "-v", f"{output}:/output",
                 "-e", "SEGGPT_WORKSPACE=/ws", "-e", "SEGGPT_OUTPUT=/output"])
    model_dir = "/models"
    if step.ep == "tensorrt-context":
        model_dir = "/contexts"
        args.extend(["-v", f"{contexts}:/contexts:ro", "-w", model_dir,
                     "-e", "NVIDIA_TF32_OVERRIDE=0"])
    else:
        args.extend(["-v", f"{models}:/models:ro"])
    if step.round:
        args.append("-i")
    if timed:
        args.extend(["-e", "SEGGPT_I31_TIMED=1"])
        if step.language == "python":
            worker = ROOT / "tools/attribution/inference.py"
            args.extend(["-v", f"{worker}:/app/tools/attribution/inference.py:ro"])
        elif rust_binary is not None:
            args.extend(["-v", f"{rust_binary}:/usr/local/bin/seggpt_rs:ro"])
    if nice:
        args.extend(["--entrypoint", "nice"])
    if step.language == "python":
        args.extend(["-e", "PYTHONPATH=/app:/opt/python", "seggpt-i31-desktop:python"])
        if nice:
            args.extend(["-n", "10", "python3", "-m", "tools.attribution.inference"])
    else:
        args.append("seggpt-i31-desktop:cli")
        if nice:
            args.extend(["-n", "10", "seggpt_rs"])
    return args + program(step, model_dir)


def prebuild_command(n, models, contexts, output):
    name = f"seggpt-i31-desktop-prebuild-n{n}"
    return container(name) + [
        "-e", "NVIDIA_TF32_OVERRIDE=0", "-e", "PYTHONPATH=/repo:/opt/python",
        "-v", f"{ROOT}:/repo:ro", "-v", f"{models}:/models:ro",
        "-v", f"{contexts}:/contexts", "-v", f"{output}:/output",
        "--entrypoint", "python3", "seggpt-i31-desktop:python",
        "-m", "tools.attribution.prebuild_context", "/models", "/contexts", str(n),
    ]


def available_kib(meminfo):
    return next(int(line.split()[1]) for line in meminfo.splitlines()
                if line.startswith("MemAvailable:"))


def require_memory(available):
    if available < 6 * GIB_KIB:
        raise HostMemoryPressure(f"WSL 可用記憶體低於 6 GiB：{available / GIB_KIB:.2f} GiB")


def host_memory_kib():
    return available_kib(Path("/proc/meminfo").read_text())


# 預設桌機；Jetson 共用實驗室機改用 jetson_host 的容器、閘門、鎖與遙測。
HOST = os.environ.get("SEGGPT_ATTRIBUTION_HOST", "desktop")
TAIPEI = ZoneInfo("Asia/Taipei")
HOLIDAYS = frozenset({date(2027, 1, 1)})
FIRST_DAY = date(2026, 12, 30)
LAST_DAY = date(2027, 1, 29)


def clock():
    return datetime.now(TAIPEI)


def next_start(now, seconds, holidays=HOLIDAYS):
    """回傳最早候選時間。未核對的日曆不開格。"""
    if now.utcoffset() is None or not 0 < seconds < 19 * 3600:
        raise ValueError("須提供含時區時間與可在單一時段完成的秒數")
    if HOST == "jetson":
        return now
    now = now.astimezone(TAIPEI)
    day = max(now.date(), FIRST_DAY)
    while day <= LAST_DAY:
        if day.weekday() < 5 and day not in holidays:
            start = max(now, datetime.combine(day, daytime(3), TAIPEI))
            if start + timedelta(seconds=seconds) < datetime.combine(day, daytime(22), TAIPEI):
                return start
        day += timedelta(days=1)
    return None


class WindowClosed(Exception):
    """本格不再符合開工條件，交由外層釋鎖重排。"""


def check_start(seconds):
    now = clock()
    if next_start(now, seconds) != now:
        raise WindowClosed


def overrun(started, now, remaining=0):
    if HOST == "jetson":
        return False
    close = started.replace(hour=22, minute=0, second=0, microsecond=0)
    limit = close + timedelta(minutes=5)
    return now >= limit or (now >= close and now + timedelta(seconds=remaining) > limit)


def local_label():
    """SEGGPT_LOCAL_LABEL 指定 seggpt.local 的值，預設依量測平台選擇。"""
    default = "i46" if HOST == "jetson" else "i31"
    return "seggpt.local=" + (os.environ.get("SEGGPT_LOCAL_LABEL") or default)


def stop_owned(cidfile, name, token, owner=None):
    """只對本次 docker run 回寫且仍符合身分的完整 ID 操作。"""
    if not cidfile.exists():
        return
    cid = cidfile.read_text().strip()
    if len(cid) != 64 or any(c not in "0123456789abcdef" for c in cid):
        raise RuntimeError("容器 ID 尚未確認")
    result = subprocess.run(["docker", "inspect", "--type", "container", cid],
                            text=True, capture_output=True, timeout=10)
    if result.returncode:
        if "No such" in result.stderr:
            return
        raise RuntimeError("無法查核容器身分")
    info, = json.loads(result.stdout)
    labels = info["Config"]["Labels"] or {}
    if owner is None:
        owner = local_label().split("=", 1)[1]
    if (info["Id"] != cid or info["Name"] != "/" + name or
            labels.get("seggpt.local") != owner or labels.get("seggpt.run") != token):
        raise RuntimeError("容器身分不符，拒絕停止")
    subprocess.run(["docker", "stop", "--time", "1", cid],
                   capture_output=True, check=True, timeout=15)


@contextmanager
def watched(command_line, *, seconds, duration=0):
    """監看具名程序，無可觀測進度時等到寬限上限。"""
    if command_line[:2] != ["docker", "run"]:
        raise ValueError("須為具名的 docker run")
    name = command_line[command_line.index("--name") + 1]
    token = uuid4().hex
    with tempfile.TemporaryDirectory() as tmp:
        cid = Path(tmp) / "cid"
        # 有些 stage 也傳入本機標籤。只保留本次啟動時的值，清理時沿用同一身分。
        label = local_label()
        tail = []
        for arg in command_line[2:]:
            if tail and tail[-1] == "--label" and arg.startswith("seggpt.local="):
                tail.pop()
            elif not arg.startswith("--label=seggpt.local="):
                tail.append(arg)
        args = [*command_line[:2], "--cidfile", str(cid), "--label", label,
                "--label", f"seggpt.run={token}", *tail]
        done = Event()
        expired = Event()
        errors = []
        started = clock()
        check_start(seconds)
        begin = monotonic()

        def stop():
            stop_owned(cid, name, token, label.split("=", 1)[1])

        def watch():
            while not done.wait(5):
                remaining = max(0, duration - (monotonic() - begin))
                if overrun(started, clock(), remaining):
                    expired.set()
                    try:
                        if not cid.exists() or not cid.stat().st_size:
                            continue
                        stop()
                    except Exception as error:
                        errors.append(error)
                    return

        thread = Thread(target=watch, daemon=True)
        thread.start()
        try:
            yield args, stop
        finally:
            done.set()
            thread.join()
            if errors:
                raise errors[0]
            stop()
            if expired.is_set() or overrun(started, clock()):
                raise WindowClosed("超過當日收尾門檻")


def archive_cell(paths, reason):
    attempts = paths[0].parent / "attempts"
    attempts.mkdir(parents=True, exist_ok=True)
    archive = Path(tempfile.mkdtemp(dir=attempts))
    for path in paths:
        if path.exists():
            path.rename(archive / path.name)
    write_json(archive / "retry.json", {"status": "retry", "reason": reason,
                                       "time": clock().isoformat()})


def qualify(seconds, start_gib):
    if HOST == "jetson":
        def give_up(_, began=monotonic()):
            if monotonic() - began >= jetson_host.GATE_SECONDS:
                raise WindowClosed("閘門逾時，釋放共用量測鎖")

        wait_for_host(start_gib, max_load=2, quiet_seconds=60, check=give_up)
        return
    check_start(seconds)
    wait_for_host(start_gib, max_load=2, quiet_seconds=60,
                  check=lambda elapsed: check_start(seconds - min(elapsed, 60)))
    check_start(seconds - 60)


@contextmanager
def admission(seconds, start_gib):
    """共用鎖涵蓋完整一格，包含配對內第二次負載檢查。"""
    inherited = os.environ.get("SEGGPT_I31_LOCK_FD")
    if inherited:
        fd = int(inherited)
        if not os.path.samestat(os.fstat(fd), LOCK.stat()):
            raise RuntimeError("繼承的 fd 未指向桌機佇列鎖")
        fcntl.flock(fd, fcntl.LOCK_UN)
    if seconds <= 60:
        raise ValueError("預算須含安靜窗與量測時間")
    while True:
        now = clock()
        candidate = next_start(now, seconds)
        if candidate != now:
            if candidate is None:
                print("等待更新假日日曆", flush=True)
                sleep(3600)
            else:
                sleep(min(3600, (candidate - now).total_seconds()))
            continue
        with desktop_lock(nonblocking=True) as acquired:
            if acquired:
                try:
                    qualify(seconds, start_gib)
                except WindowClosed:
                    gated = True
                else:
                    gated = False
                if not gated:
                    started = clock()
                    print(f"開格 {started.isoformat()} 預算 {seconds}s（含安靜窗）", flush=True)
                    try:
                        yield
                    finally:
                        print(f"離格 {clock().isoformat()}", flush=True)
                    return
        if acquired and gated:
            if HOST != "jetson":
                continue
            sleep(jetson_host.REQUEUE_SECONDS)
            continue
        sleep(5)


def run_cell(seconds, work, *, start_gib=6, retry=None):
    while True:
        with admission(seconds, start_gib):
            try:
                return work()
            except WindowClosed:
                if retry is None:
                    raise
                retry()


def run_container(args, **kwargs):
    with watched(args, seconds=kwargs["timeout"] + 30) as (command, _):
        return subprocess.run(command, **kwargs)


def wait_for_host(start_gib, *, max_load=None, quiet_seconds=0, check=None):
    quiet_since = None
    while True:
        now = monotonic()
        quiet = (host_memory_kib() >= start_gib * GIB_KIB
                 and (max_load is None or os.getloadavg()[0] <= max_load))
        if quiet and HOST == "jetson":
            quiet = jetson_host.sample_gr3d() <= jetson_host.MAX_GR3D
        elif quiet:
            try:
                quiet = not subprocess.check_output(["docker", "ps", "-q"], text=True, timeout=15).strip()
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
                print(f"Docker 查詢失敗（{type(error).__name__}），重設安靜窗後重試", flush=True)
                quiet = False
        if check:
            check(now - quiet_since if quiet and quiet_since is not None else 0)
        if quiet:
            if quiet_since is None:
                quiet_since = now
            if now - quiet_since >= quiet_seconds:
                return
        else:
            quiet_since = None
        sleep(5)


@contextmanager
def jetson_lock(nonblocking):
    # 其他組在輪與輪之間只讓出數秒，輪詢會一直錯過；一律阻塞等待。
    del nonblocking
    with jetson_host.LOCK.open("a") as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        jetson_host.write_owner(3600)
        try:
            yield True
        finally:
            jetson_host.clear_owner()


@contextmanager
def desktop_lock(*, nonblocking=False):
    if HOST == "jetson":
        with jetson_lock(nonblocking) as acquired:
            yield acquired
        return
    LOCK.parent.mkdir(exist_ok=True)
    inherited = os.environ.get("SEGGPT_I31_LOCK_FD")
    handle = nullcontext(int(inherited)) if inherited else LOCK.open("a")
    with handle as lock_file:
        if inherited and not os.path.samestat(os.fstat(lock_file), LOCK.stat()):
            raise RuntimeError("繼承的 fd 未指向桌機佇列鎖")
        try:
            fcntl.flock(lock_file, fcntl.LOCK_EX | (fcntl.LOCK_NB if nonblocking else 0))
        except BlockingIOError:
            if not nonblocking:
                raise
            yield False
            return
        try:
            yield True
        finally:
            if inherited and nonblocking:
                fcntl.flock(lock_file, fcntl.LOCK_UN)


@contextmanager
def monitor(name, *, start_gib, budget=690, qualified=False, command=None):
    # 整對程序由外層持鎖，第二端仍須重新通過安靜窗。
    with nullcontext() if qualified else admission(budget, start_gib):
        if command is None:
            raise ValueError("缺少受監看的容器命令")
        with watched(command, seconds=budget - 60) as (args, stop_owned_run):
            with sample_host(name, stop_owned_run) as observations:
                yield observations, args


@contextmanager
def sample_host(name, stop_owned_run):
    stop = Event()
    errors = []
    observations = []
    start = monotonic()
    counters = Counters(name)

    def sample():
        while not stop.is_set():
            available = host_memory_kib()
            try:
                require_memory(available)
            except HostMemoryPressure as error:
                errors.append(error)
                stop_owned_run()
                return
            cpu = counters.snapshot()
            observations.append({"seconds": monotonic() - start,
                                 "available_kib": available, "loadavg_1m": os.getloadavg()[0], **cpu})
            stop.wait(0.25)

    thread = Thread(target=sample, daemon=True)
    thread.start()
    try:
        yield observations
    finally:
        stop.set()
        thread.join()
        if errors:
            raise errors[0]


def write_json(path, data):
    pending = path.with_suffix(".tmp")
    pending.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    pending.replace(path)


def completed_result(result):
    if "warmup" in result:
        statistics = result["statistics"]
        return result["warmup"] == 5 and all(
            len(statistics[key]["samples_ms"]) == 100 for key in ("end_to_end_ms", "session_ms")
        )
    return all(result[key] > 0 for key in (
        "first_inference_seconds", "inference_seconds", "idle_rss_bytes", "inference_peak_rss_bytes",
    ))


def resume_destination(destination, *, require_window=False):
    result = destination / "result.json"
    if result.is_file():
        try:
            data = json.loads(result.read_text())
            if isinstance(data, dict) and completed_result(data):
                if not require_window:
                    return False
                window = data["inference_window"]
                expected = 100 if "warmup" in data else 1
                if (window["inferences"] == expected and
                        window["end_unix_seconds"] > window["start_unix_seconds"]):
                    return False
        except (json.JSONDecodeError, KeyError, TypeError):
            pass
    if destination.exists():
        attempts = destination.parent / "attempts"
        attempts.mkdir(exist_ok=True)
        archive = Path(tempfile.mkdtemp(dir=attempts))
        destination.rename(archive / destination.name)
    return True


@contextmanager
def monitor_gpu(destination):
    if HOST == "jetson":
        with jetson_host.monitor_gpu(destination):
            yield
        return
    samples = destination / "gpu-samples.csv"
    command = [
        "/usr/lib/wsl/lib/nvidia-smi",
        "--query-gpu=timestamp,index,utilization.gpu,memory.used,power.draw,temperature.gpu,clocks.sm,clocks.mem",
        "--format=csv", f"--loop-ms={GPU_SAMPLE_PERIOD_MS}",
    ]
    with samples.open("w") as raw, (destination / "gpu-sampler.log").open("w") as errors:
        with subprocess.Popen(command, stdout=raw, stderr=errors, env={**os.environ, "TZ": "UTC"}) as sampler:
            try:
                yield
                sleep(3 * GPU_SAMPLE_PERIOD_MS / 1000)
                if sampler.poll() is not None:
                    raise RuntimeError(f"GPU 取樣程序提早結束，狀態 {sampler.returncode}")
            finally:
                if sampler.poll() is None:
                    sampler.terminate()
                    try:
                        sampler.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        sampler.kill()
    with samples.open() as raw:
        if not next(raw, "").startswith("timestamp,") or not next(raw, "").strip():
            raise RuntimeError("nvidia-smi 未輸出 GPU 樣本")


def measure_warm(command_line, log, *, count, timeout):
    offset = time() - monotonic()
    markers = []
    with subprocess.Popen(command_line, stdout=subprocess.PIPE, stderr=log, text=True) as child:
        def record():
            for line in child.stdout:
                if line.rstrip() in ("I31_INFERENCE_BEGIN", "I31_INFERENCE_END"):
                    markers.append((line.rstrip(), monotonic()))
                print(line, end="", file=log, flush=True)

        reader = Thread(target=record)
        reader.start()
        try:
            status = child.wait(timeout=timeout)
        finally:
            if child.poll() is None:
                child.kill()
            reader.join()
    if status:
        raise subprocess.CalledProcessError(status, command_line)
    if [name for name, _ in markers] != ["I31_INFERENCE_BEGIN", "I31_INFERENCE_END"]:
        raise RuntimeError("暖機後推論起訖標記遺失、重複或順序不符")
    return inference_window(offset, markers[0][1], markers[1][1], count)


def gpu_start_temperature():
    if HOST == "jetson":
        return jetson_host.gpu_start_temperature()
    output = subprocess.check_output([
        "/usr/lib/wsl/lib/nvidia-smi", "--query-gpu=timestamp,temperature.gpu",
        "--format=csv,noheader,nounits",
    ], text=True, timeout=10, env={**os.environ, "TZ": "UTC"})
    row, = output.strip().splitlines()
    timestamp, temperature = (value.strip() for value in row.split(","))
    return {"timestamp_utc": timestamp, "temperature_c": float(temperature)}


def execute(step, args, destination, *, require_window=False, qualified_budget=None):
    destination.mkdir()
    load = None
    try:
        with ((destination / "container.log").open("w") as log,
              monitor(step.name, start_gib=8, command=args, budget=qualified_budget or 690,
                      qualified=qualified_budget is not None) as (load, args), monitor_gpu(destination)):
            if step.round:
                def pid():
                    return int(subprocess.check_output([
                        "docker", "inspect", "--format", "{{.State.Pid}}", step.name,
                    ], text=True, timeout=10))

                result = measure(args, timeout=300, resolve_pid=pid, stderr=log)
            else:
                if require_window:
                    gpu_before = gpu_start_temperature()
                    check_start((qualified_budget or 690) - 60)
                    window = measure_warm(args, log, count=100, timeout=600)
                else:
                    subprocess.run(args, stdout=log, stderr=subprocess.STDOUT, check=True, timeout=600)
                raw = json.loads((destination / f"sweep-n{step.n}" / "latency.json").read_text())
                if any(len(raw[key]) != 100 for key in ("end_to_end_ms", "session_ms")):
                    raise RuntimeError("暖機後應各有 100 筆樣本")
                timing_keys = ("end_to_end_ms", "session_ms", "preprocess_ms", "postprocess_ms")
                result = {"warmup": 5, "statistics": {
                    key: latency(raw[key]) for key in timing_keys if key in raw
                }}
                if require_window:
                    result["inference_window"] = window
                    result["gpu_before_inference_run"] = gpu_before
    finally:
        if load:
            write_json(destination / "host-samples.json", load)
    values = [entry["loadavg_1m"] for entry in load]
    result["host_load"] = load_summary(values[0], values, os.getloadavg()[0])
    result["host_samples"] = load
    if "inference_window" in result:
        result["inference_window"]["gpu_sample_period_seconds"] = GPU_SAMPLE_PERIOD_MS / 1000
    write_json(destination / "result.json", result)


def run_measurement(step, command_line, destination, *, resume, require_window=False):
    if resume and not resume_destination(destination, require_window=require_window):
        return
    while True:
        try:
            if require_window:
                execute(step, command_line, destination, require_window=True)
            else:
                execute(step, command_line, destination)
            return
        except WindowClosed:
            archive_cell([destination], "window")
        except HostMemoryPressure as error:
            print(f"{step.name}：{error}，等待桌機恢復後重試", flush=True)
            resume_destination(destination)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("data", "models", "contexts", "output"):
        parser.add_argument(f"--{key}", required=True, type=lambda path: Path(path).resolve())
    parser.add_argument("--run", action="store_true", help="獲得桌機 GPU 授權後才使用")
    parser.add_argument("--prebuild", action="store_true", help="先建立外部 EPContext")
    parser.add_argument("--resume", action="store_true", help="保留已完成組別並重跑其餘組別")
    parser.add_argument("--n", type=int, choices=COUNTS)
    parser.add_argument("--ep", choices=EPS)
    args = parser.parse_args()
    if args.prebuild and args.resume:
        parser.error("--resume 僅支援量測")

    if args.prebuild:
        jobs = [
            (None, args.output / f"seggpt-i31-desktop-prebuild-n{n}",
             prebuild_command(n, args.models, args.contexts, args.output))
            for n in COUNTS if args.n in (None, n)
        ]
    else:
        jobs = [
            (step, args.output / step.name,
             command(step, args.data, args.models, args.contexts, args.output / step.name))
            for step in plan() if args.n in (None, step.n) and args.ep in (None, step.ep)
        ]

    if not args.run:
        for _, _, command_line in jobs:
            print(shlex.join(command_line))
        return

    args.output.mkdir(parents=True, exist_ok=True)
    args.contexts.mkdir(parents=True, exist_ok=True)
    for step, destination, command_line in jobs:
        if step is not None:
            run_measurement(step, command_line, destination, resume=args.resume)
            continue
        destination.mkdir()
        with (destination / "container.log").open("w") as log:
            with monitor(destination.name, start_gib=18, budget=1890, command=command_line) as (load, command_line), monitor_gpu(destination):
                subprocess.run(command_line, stdout=log, stderr=subprocess.STDOUT,
                               check=True, timeout=1800)
        write_json(destination / "host-samples.json", load)


if __name__ == "__main__":
    main()
