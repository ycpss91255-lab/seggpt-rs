"""以固定到達率或固定併發數產生 HTTP 負載。"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPException
from itertools import count
import json
import math
from pathlib import Path
from time import monotonic, sleep
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

BOUNDARY = "seggpt-i31"
CONTENT_TYPE = f"multipart/form-data; boundary={BOUNDARY}"


def multipart(target, refs, masks):
    fields = [("target", target), *(("refs", value) for value in refs),
              *(("masks", value) for value in masks)]
    return b"".join(
        f'--{BOUNDARY}\r\nContent-Disposition: form-data; name="{name}"; filename="{name}.png"'
        '\r\nContent-Type: image/png\r\n\r\n'.encode() + value + b"\r\n"
        for name, value in fields
    ) + f"--{BOUNDARY}--\r\n".encode()


def summarize(rows, duration):
    from tools.attribution.sampling import latency

    buckets = []
    for start in range(0, duration, 60):
        end = min(start + 60, duration)
        offered = [row for row in rows if start <= row["second"] < end]
        # 延遲依到達時窗歸組，吞吐依成功完成時間歸組。
        drops = sum(row["status"] == "client-capacity" for row in offered)
        accepted = [row["latency_ms"] for row in offered if row["status"] == 200]
        completed = sum(row["status"] == 200 and start <= row["completed_second"] < end for row in rows)
        stats = latency(accepted) if accepted else {}
        buckets.append({"second": start, "offered": len(offered),
                        "dispatched": len(offered) - drops, "capacity_drops": drops,
                        "successful": len(accepted), "completed": completed,
                        "errors": len(offered) - len(accepted),
                        "completed_per_second": completed / (end - start),
                        **{key: stats.get(key) for key in ("p50_ms", "p90_ms", "p99_ms")}})
    return buckets


def run(url, body, *, rate, duration, parallel, timeout):
    if ((rate is not None and (not math.isfinite(rate) or rate <= 0))
            or not math.isfinite(timeout) or min(duration, parallel, timeout) <= 0):
        raise ValueError("rate, duration, parallelism and timeout must be positive")
    urls = [url] if isinstance(url, str) else list(url)
    if not urls:
        raise ValueError("至少需要一個 HTTP worker")
    sequence = count()
    rows = []
    pending = set()

    def send(second):
        index = next(sequence) % len(urls)
        payload = Request(urls[index], data=body, headers={"Content-Type": CONTENT_TYPE})
        sent = monotonic()
        if second is None:
            second = sent - start
            if second >= duration:
                return None
        row = {"second": second, "dispatch_second": sent - start, "worker": index}
        try:
            with urlopen(payload, timeout=timeout) as response:
                response.read()
                row["status"] = response.status
        except HTTPError as error:
            row["status"] = error.code
            error.close()
        except (URLError, OSError, HTTPException) as error:
            row["status"] = "timeout" if isinstance(getattr(error, "reason", error), TimeoutError) else "transport-error"
        finished = monotonic()
        row["completed_second"] = finished - start
        row["latency_ms"] = 1000 * (finished - sent)
        return row

    def lane():
        samples = []
        while (row := send(None)) is not None:
            samples.append(row)
        return samples

    with ThreadPoolExecutor(max_workers=parallel) as workers:
        start = monotonic()
        if rate is None:
            # 每個執行緒同時只有一筆請求，收到回應或錯誤後立即補送。
            lanes = [workers.submit(lane) for _ in range(parallel)]
            return sorted((row for future in lanes for row in future.result()), key=lambda row: row["second"])
        for index in range(math.ceil(rate * duration)):
            second = index / rate
            sleep(max(0, start + second - monotonic()))
            done = {future for future in pending if future.done()}
            rows.extend(future.result() for future in done)
            pending.difference_update(done)
            if len(pending) < parallel:
                pending.add(workers.submit(send, second))
            else:
                rows.append({"second": second, "status": "client-capacity"})
        rows.extend(future.result() for future in pending)
        sleep(max(0, start + duration - monotonic()))
    return sorted(rows, key=lambda row: row["second"])


def wait_ready(urls):
    deadline = monotonic() + 150
    for url in urls:
        while monotonic() < deadline:
            try:
                with urlopen(url.rsplit("/", 1)[0] + "/healthz", timeout=1):
                    break
            except OSError:
                sleep(0.5)
        else:
            raise TimeoutError("HTTP worker 未就緒")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", action="append")
    parser.add_argument("--body", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--rate", type=float)
    mode.add_argument("--fixed-concurrency", action="store_true")
    parser.add_argument("--duration", type=int, required=True)
    parser.add_argument("--parallel", type=int, required=True)
    parser.add_argument("--timeout", type=float, default=10)
    args = parser.parse_args()
    from time import time
    body = args.body.read_bytes()
    started = time()
    rows = run(args.url or ["http://127.0.0.1:8888/infer"], body, rate=args.rate, duration=args.duration,
               parallel=args.parallel, timeout=args.timeout)
    print(json.dumps({"started_unix": started, "duration_seconds": args.duration,
                      "samples": rows, "minutes": summarize(rows, args.duration)}))


if __name__ == "__main__":
    main()
