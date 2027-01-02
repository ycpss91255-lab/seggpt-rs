"""在首次推論完成、worker 等待輸出遮罩時，核對實際映射的動態庫。"""
import hashlib
import json
import os
from pathlib import Path
import re
import select
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic


def validate(language, names):
    required = ["libonnxruntime_providers_tensorrt", "libonnxruntime_providers_cuda",
                "libnvinfer", "libnvinfer_plugin", "libcudnn", "libcublas", "libcublasLt", "libcudart"]
    required.append("onnxruntime_pybind11_state" if language == "python" else "libonnxruntime")
    missing = [stem for stem in required if not any(name.startswith(stem + ".") for name in names)]
    if missing:
        raise ValueError(f"{language} 缺少映射 {missing}")


def capture(pid, language):
    paths = set()
    for line in Path(f"/proc/{pid}/maps").read_text().splitlines():
        fields = line.split(maxsplit=5)
        if len(fields) == 6 and fields[5].startswith("/") and re.search(r"\.so(?:\.\d+)*$", fields[5]):
            paths.add(Path(fields[5]))
    validate(language, [path.name for path in paths])
    rows = []
    for path in sorted(paths):
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
        rows.append(f"{language} {digest.hexdigest()}  {path}")
    return rows


def probe(language, command, directory):
    with TemporaryDirectory(dir=directory) as tmp:
        fifo = Path(tmp) / "mask"
        os.mkfifo(fifo)
        env = dict(os.environ, I35_MASK=str(fifo))
        with subprocess.Popen(command, stdout=subprocess.PIPE, env=env) as worker:
            try:
                ready = False
                for line in worker.stdout:
                    if not line.startswith(b"I35 "):
                        continue
                    event = json.loads(line[4:])
                    if event["event"] == "ready":
                        ready = event.get("pid") == worker.pid
                    if event["event"] == "done":
                        break
                else:
                    raise RuntimeError(f"{language} 在 done 前退出")
                if not ready:
                    raise RuntimeError(f"{language} 缺少對應 PID 的 ready")
                rows = capture(worker.pid, language)
                # 兩端都會在 done 後開啟 I35_MASK。讀完再等待退出，避免大遮罩填滿管道。
                fd = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
                try:
                    size = 0
                    deadline = monotonic() + 30
                    while select.select([fd], [], [], max(0, deadline - monotonic()))[0]:
                        block = os.read(fd, 65536)
                        if not block:
                            break
                        size += len(block)
                    else:
                        raise TimeoutError(f"{language} 等待遮罩逾時")
                finally:
                    os.close(fd)
                if not size or worker.wait(timeout=30):
                    raise RuntimeError(f"{language} 遮罩為空或 worker 失敗")
                return rows
            finally:
                if worker.poll() is None:
                    worker.kill()


if __name__ == "__main__":
    rust, directory = sys.argv[1:]
    for label, executable in (("python", [sys.executable, "-m", "tools.attribution.jetson.worker"]),
                              ("rust", [rust, "--i35-worker"])):
        args = [*executable, "tensorrt", "1", "cold", "/ws/cache/models/context_n1.onnx"]
        for row in probe(label, args, directory):
            print(row, flush=True)
