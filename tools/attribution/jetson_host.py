"""Jetson（JetPack 7）共用實驗室機的主機設定：容器、閘門、共用量測鎖與遙測。

由 desktop.py 在 SEGGPT_ATTRIBUTION_HOST=jetson 時使用；桌機行為不變。
"""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import re
import subprocess
from threading import Event, Thread
from time import sleep, time

IMAGE = os.environ.get("SEGGPT_JETSON_IMAGE", "seggpt-jetson7:i46")
WORKSPACE = Path(os.environ.get("SEGGPT_JETSON_WORKSPACE", Path.home() / "seggpt_rust_ws"))
LOCK = WORKSPACE / "cache/measure.lock"
OWNER = WORKSPACE / "cache/measure.owner"
ISSUE = "#46"
DEVFREQ = Path("/sys/class/devfreq/17000000.gpu/cur_freq")
THERMAL = Path("/sys/class/thermal")
TEGRASTATS = ["tegrastats", "--interval", "500"]
PERIOD = 0.5
# 共用實驗室機的閘門：1 分鐘負載、GR3D 閒置；超過上限未成立就釋放鎖重排。
MAX_GR3D = 5
GATE_SECONDS = 600
REQUEUE_SECONDS = 120


# 冒煙測試：15 GiB 上限在統一記憶體上 N=8 CUDA 會 OOM，兩端同設 28 GiB 才完成。
N8_ARENA_BYTES = 28 * 1024**3


def container(name, network="none"):
    return ["docker", "run", "--rm", "--name", name, "--device", "nvidia.com/gpu=all",
            "--network", network, "--label", "seggpt.desktop=i31",
            "-e", f"SEGGPT_N8_ARENA_BYTES={N8_ARENA_BYTES}",
            # Rust CLI 自建 engine 時預設 level 0；改用 level 3，與正式 engine 及 Python 一致。
            "-e", "SEGGPT_JETSON_TRT_PROFILE=level3"]


def gr3d(line):
    match = re.search(r"\bGR3D_FREQ (\d+)%", line)
    return int(match[1]) if match else None


def sample_gr3d(count=3):
    """主機 tegrastats 取數筆 GR3D 平均；無讀值視為忙碌。"""
    try:
        output = subprocess.run(["tegrastats", "--interval", "1000"], capture_output=True, text=True,
                                timeout=count + 1.5).stdout
    except subprocess.TimeoutExpired as expired:
        output = expired.stdout.decode() if isinstance(expired.stdout, bytes) else (expired.stdout or "")
    values = [value for line in output.splitlines() if (value := gr3d(line)) is not None][:count]
    return sum(values) / len(values) if values else 100


def write_owner(seconds):
    now = datetime.now(timezone.utc).astimezone()
    OWNER.write_text(f"issue={ISSUE} start={now.isoformat(timespec='seconds')} "
                     f"expected_end={(now + timedelta(seconds=seconds)).isoformat(timespec='seconds')} "
                     f"task=round2 pid={os.getpid()}\n")


def clear_owner():
    OWNER.write_text("")


@contextmanager
def monitor_gpu(destination):
    """主機 tegrastats 原始行與 GPU devfreq 頻率，皆附 Unix epoch 秒數。"""
    stop = Event()
    with ((destination / "host-tegrastats.tsv").open("w") as raw,
          (destination / "host-gpufreq.tsv").open("w") as frequency,
          (destination / "gpu-sampler.log").open("w") as errors):
        def read_frequency():
            while not stop.is_set():
                try:
                    value = DEVFREQ.read_text().strip()
                except OSError as error:
                    value = f"error {error}"
                frequency.write(f"{time():.6f}\t{value}\n")
                frequency.flush()
                stop.wait(PERIOD)

        with subprocess.Popen(TEGRASTATS, stdout=subprocess.PIPE, stderr=errors, text=True) as sampler:
            def read_tegrastats():
                for line in sampler.stdout:
                    raw.write(f"{time():.6f}\t{line.rstrip()}\n")
                    raw.flush()

            threads = [Thread(target=read_frequency), Thread(target=read_tegrastats)]
            for thread in threads:
                thread.start()
            try:
                yield
                sleep(3 * PERIOD)
                if sampler.poll() is not None:
                    raise RuntimeError(f"tegrastats 提早結束，狀態 {sampler.returncode}")
            finally:
                stop.set()
                if sampler.poll() is None:
                    sampler.terminate()
                    try:
                        sampler.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        sampler.kill()
                for thread in threads:
                    thread.join()
    if not (destination / "host-tegrastats.tsv").read_text().strip():
        raise RuntimeError("tegrastats 未輸出樣本")


def gpu_start_temperature():
    """GPU 溫度區；GPU 區讀不到（實機常回 ENODATA）時改用 tj，並記錄來源。"""
    zones = {}
    for zone in sorted(THERMAL.glob("thermal_zone*")):
        try:
            zones[(zone / "type").read_text().strip()] = zone
        except OSError:
            continue
    for kind in ("gpu-thermal", "tj-thermal"):
        if kind not in zones:
            continue
        try:
            milli = int((zones[kind] / "temp").read_text())
        except (OSError, ValueError):
            continue
        return {"timestamp_utc": datetime.now(timezone.utc).strftime("%Y/%m/%d %H:%M:%S.%f")[:-3],
                "temperature_c": milli / 1000, "zone": kind}
    raise RuntimeError("gpu-thermal 與 tj-thermal 都讀不到溫度")


def rust_binary(name):
    """round-2 以 stages/jetson/build.sh 建置的 jetson feature binary。"""
    return WORKSPACE / "cache/target-round2/release" / name


def context_files(n):
    """EPContext 模型與它引用的 engine 實體檔，供不經 /ws/cache 的單檔掛載。"""
    models = WORKSPACE / "cache/models"
    return models / f"context_n{n}.onnx", (models / f"engine_n{n}.engine").resolve()


def gpu_points(destination):
    """主機 tegrastats 的 GPU 溫度與 devfreq 頻率，依時間排序；缺值為 None。"""
    points = []
    for line in (destination / "host-tegrastats.tsv").read_text().splitlines():
        stamp, _, reading = line.partition("\t")
        match = re.search(r"\bgpu@(-?\d+(?:\.\d+)?)C", reading)
        points.append({"unix": float(stamp), "temperature_c": float(match[1]) if match else None,
                       "sm_mhz": None})
    for line in (destination / "host-gpufreq.tsv").read_text().splitlines():
        stamp, _, value = line.partition("\t")
        if value.isdigit():  # 讀取失敗的列保留在原始檔，不當成樣本
            points.append({"unix": float(stamp), "temperature_c": None, "sm_mhz": int(value) / 1e6})
    return sorted(points, key=lambda point: point["unix"])
