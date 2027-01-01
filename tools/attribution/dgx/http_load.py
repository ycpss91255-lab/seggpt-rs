"""以固定到達率或固定並行數量測 HTTP 服務。"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import math
from pathlib import Path
import socket
from time import monotonic, sleep
from urllib.parse import urlsplit

BOUNDARY = "seggpt-i48"
BACKOFF = 0.005
CONTENT_TYPE = f"multipart/form-data; boundary={BOUNDARY}"


def multipart(target, refs, masks):
    fields = [("target", target), *(("refs", value) for value in refs),
              *(("masks", value) for value in masks)]
    return b"".join(
        f'--{BOUNDARY}\r\nContent-Disposition: form-data; name="{name}"; filename="{name}.png"'
        '\r\nContent-Type: image/png\r\n\r\n'.encode() + value + b"\r\n"
        for name, value in fields
    ) + f"--{BOUNDARY}--\r\n".encode()


def read_head(stream):
    status = int(stream.readline().split(None, 2)[1])
    while stream.readline().strip():
        pass
    return status


def post(url, body, timeout):
    """先等服務准入再送內容，讓忙碌時的 429 不受未讀內容造成的連線重設影響。"""
    target = urlsplit(url)
    head = (f"POST {target.path} HTTP/1.1\r\nHost: {target.netloc}\r\nContent-Type: {CONTENT_TYPE}\r\n"
            f"Content-Length: {len(body)}\r\nExpect: 100-continue\r\nConnection: close\r\n\r\n")
    with socket.create_connection((target.hostname, target.port), timeout) as connection, \
            connection.makefile("rb") as stream:
        connection.sendall(head.encode())
        status = read_head(stream)
        if status == 100:
            connection.sendall(body)
            status = read_head(stream)
        stream.read()
    return status


def post_response(url, body, timeout):
    """驗證專用，保留完整回應並處理分塊傳輸。"""
    from http.client import HTTPConnection

    target = urlsplit(url)
    connection = HTTPConnection(target.hostname, target.port, timeout=timeout)
    try:
        connection.request("POST", target.path, body, {"Content-Type": CONTENT_TYPE})
        response = connection.getresponse()
        return response.status, response.read()
    finally:
        connection.close()


def summarize(rows, duration):
    from rust.jetson.deployment_summary import percentile

    buckets = []
    for start in range(0, duration, 60):
        end = min(start + 60, duration)
        offered = [row for row in rows if start <= row["second"] < end]
        accepted = [row["latency_ms"] for row in offered if row["status"] == 200]
        completed = sum(row["status"] == 200 and start <= row["completed_second"] < end for row in rows)
        accepted.sort()
        buckets.append({"second": start, "offered": len(offered),
                        "errors": len(offered) - len(accepted),
                        "completed_per_second": completed / (end - start),
                        **{f"p{p}_ms": percentile(accepted, p / 100) if accepted else None
                           for p in (50, 90, 99)}})
    return buckets


def run(url, body, *, rate=None, duration, parallel, timeout):
    if (rate is not None and (not math.isfinite(rate) or rate <= 0)
            or not math.isfinite(timeout) or min(duration, parallel, timeout) <= 0):
        raise ValueError("rate, duration, parallelism and timeout must be positive")
    urls = [url] if isinstance(url, str) else url
    rows = []
    pending = set()

    def send(second, address):
        sent = monotonic()
        row = {"second": second, "dispatch_second": sent - start}
        try:
            row["status"] = post(address, body, timeout)
        except TimeoutError:
            row["status"] = "timeout"
        except (OSError, IndexError, ValueError):
            row["status"] = "transport-error"
        finished = monotonic()
        row["completed_second"] = finished - start
        row["latency_ms"] = 1000 * (finished - sent)
        return row

    def continuous(address):
        samples = []
        while (second := monotonic() - start) < duration:
            attempts = 1
            while (row := send(second, address))["status"] == 429 and monotonic() - start < duration:
                sleep(BACKOFF)
                attempts += 1
            # 延遲從第一次送出算起，包含服務忙碌時的重試。
            row["latency_ms"] = 1000 * (row["completed_second"] - second)
            samples.append({**row, "attempts": attempts})
        return samples

    with ThreadPoolExecutor(max_workers=parallel) as workers:
        start = monotonic()
        if rate is None:
            tasks = [workers.submit(continuous, urls[index % len(urls)]) for index in range(parallel)]
            for task in tasks:
                rows.extend(task.result())
            return sorted(rows, key=lambda row: row["second"])

        for index in range(math.ceil(rate * duration)):
            second = index / rate
            sleep(max(0, start + second - monotonic()))
            done = {future for future in pending if future.done()}
            rows.extend(future.result() for future in done)
            pending.difference_update(done)
            if len(pending) < parallel:
                pending.add(workers.submit(send, second, urls[index % len(urls)]))
            else:
                rows.append({"second": second, "status": "client-capacity",
                             "completed_second": None, "latency_ms": None})
        rows.extend(future.result() for future in pending)
        sleep(max(0, start + duration - monotonic()))
    return sorted(rows, key=lambda row: row["second"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", nargs="+", default=["http://127.0.0.1:8888/infer"],
                        help="每個 worker 一個網址，依序平均分派")
    parser.add_argument("--body", type=Path, required=True)
    parser.add_argument("--rate", type=float, help="省略時以固定並行數連續送出請求")
    parser.add_argument("--duration", type=int, required=True)
    parser.add_argument("--parallel", type=int, required=True)
    parser.add_argument("--timeout", type=float, default=10)
    args = parser.parse_args()
    from time import time
    body = args.body.read_bytes()
    started = time()
    rows = run(args.url, body, rate=args.rate, duration=args.duration,
               parallel=args.parallel, timeout=args.timeout)
    print(json.dumps({"started_unix": started, "duration_seconds": args.duration,
                      "samples": rows, "minutes": summarize(rows, args.duration)}))


if __name__ == "__main__":
    main()
