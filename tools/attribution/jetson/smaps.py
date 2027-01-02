"""Jetson 程序的常駐記憶體分類。GPU 映射是 RSS 的子集，不能視為裝置記憶體。"""
from collections import Counter
from pathlib import Path
from time import time

from tools.rust_memory.smaps import FIELD, mappings


GPU_PREFIXES = ("libcuda", "libcudnn", "libcublas", "libcufft", "libcurand", "libcusolver",
                "libcusparse", "libcupti", "libnv", "libonnxruntime_providers_cuda",
                "libonnxruntime_providers_tensorrt", "libnpp", "libcudla")


def breakdown(rollup, detail, limit=10):
    # rollup 與逐映射是先後讀取的兩份資料，不用兩者相減推算檔案頁。
    totals = {m[1]: int(m[2]) for line in rollup.splitlines() if (m := FIELD.fullmatch(line))}
    if not {"Rss", "Anonymous"} <= totals.keys() or totals["Anonymous"] > totals["Rss"]:
        raise ValueError("smaps_rollup 欄位不完整或不合理")
    files, gpu = Counter(), Counter()
    mapped = anon = other = count = 0
    for path, fields in mappings(detail):
        if not {"Rss", "Anonymous"} <= fields.keys() or fields["Anonymous"] > fields["Rss"]:
            raise ValueError("smaps 欄位不完整或不合理")
        count += 1
        mapped += fields["Rss"] // 1024
        anon += fields["Anonymous"] // 1024
        backed = (fields["Rss"] - fields["Anonymous"]) // 1024
        if path.startswith("/") and not path.startswith(("/dev/", "/memfd:", "/SYSV")):
            files[path] += backed
        else:
            other += backed
        if path.startswith(("/dev/nv", "/dev/dri/", "/dev/dma_heap/")) or Path(path).name.startswith(GPU_PREFIXES):
            gpu[path] += backed
    if not count:
        raise ValueError("smaps 無映射")
    return {"rss_kib": totals["Rss"], "anonymous_kib": totals["Anonymous"],
            "mapped_rss_kib": mapped, "mapped_anonymous_kib": anon,
            "file_kib": sum(files.values()), "other_kib": other,
            "top_files_kib": dict(files.most_common(limit)),
            "gpu_kib": sum(gpu.values()), "gpu_mappings_kib": dict(gpu.most_common())}


def snapshot(pid, root=Path("/proc")):
    proc = root / str(pid)
    started = time()
    result = breakdown((proc / "smaps_rollup").read_text(),
                       (proc / "smaps").read_text(errors="replace"))
    return {"pid": pid, "time": started, "finished": time(), **result}


def rss_kib(pid):
    import os
    pages = int(Path(f"/proc/{pid}/statm").read_text().split()[1])
    return pages * os.sysconf("SC_PAGE_SIZE") // 1024


class Sampler:
    """只保留 idle 與最高的實測快照。statm 是讀取完整 smaps 的觸發條件。"""

    def __init__(self, pid):
        from threading import Event, Thread

        self.pid = pid
        self.idle = self.peak = self.error = None
        self.high = -1
        self.stop = Event()
        self.thread = Thread(target=self.monitor)

    def sample(self):
        current = rss_kib(self.pid)
        if current > self.high:
            self.high = current
            row = snapshot(self.pid)
            if self.peak is None or row["rss_kib"] > self.peak["rss_kib"]:
                self.peak = row

    def monitor(self):
        try:
            while not self.stop.is_set():
                self.sample()
                self.stop.wait(0.01)
        except (OSError, ValueError, IndexError) as error:
            self.error = type(error).__name__

    def close(self):
        self.stop.set()
        if self.thread.ident is not None:
            self.thread.join()

    def handle(self, event, pipe):
        kind = event["event"]
        if kind not in ("ready", "done"):
            return
        try:
            if kind == "ready":
                if event.get("pid") != self.pid or self.idle is not None:
                    raise ValueError("ready PID 不符或重複")
                self.idle = snapshot(self.pid)
            else:
                self.close()
                if self.error is None:
                    self.sample()
            pipe.write("RUN\n" if kind == "ready" else "EXIT\n")
            pipe.flush()
            if kind == "ready":
                self.thread.start()
        except (OSError, ValueError, IndexError) as error:
            self.error = type(error).__name__
            pipe.close()

    def result(self):
        if self.error or not self.idle or not self.peak:
            return {"error": self.error or "incomplete"}
        return {"idle": self.idle, "peak": self.peak}
