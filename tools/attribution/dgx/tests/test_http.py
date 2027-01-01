import socket
import threading
import time
import unittest
from unittest.mock import patch
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from tools.attribution.dgx import http_load, http_runner, http_service


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        time.sleep(0.15)
        self.send_response(200 if body == b"test" and
                           self.headers["Content-Type"] == http_load.CONTENT_TYPE else 400)
        self.end_headers()

    def log_message(self, *args):
        pass


class HttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.addClassCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        cls.addClassCleanup(server.shutdown)
        cls.url = f"http://127.0.0.1:{server.server_port}/infer"

    def test_open_loop(self):
        rows = http_load.run(self.url, b"test", rate=20, duration=1, parallel=1, timeout=2)
        self.assertEqual([r["second"] for r in rows], [i / 20 for i in range(20)])
        self.assertEqual({r["status"] for r in rows}, {200, "client-capacity"})
        self.assertTrue(all({"completed_second", "latency_ms"} <= r.keys() for r in rows))

    def test_closed_loop(self):
        rows = http_load.run(self.url, b"test", rate=None, duration=1, parallel=2, timeout=2)
        self.assertGreater(len(rows), 4)
        self.assertLess(rows[1]["second"], rows[0]["completed_second"])
        for row in rows:
            self.assertEqual(row["status"], 200)
            self.assertLess(row["second"], 1)
            self.assertGreater(row["latency_ms"], 0)
            self.assertGreater(row["completed_second"], row["second"])

    def test_requests_are_spread_evenly_over_worker_addresses(self):
        seen = []
        with patch.object(http_load, "post", side_effect=lambda url, *_: seen.append(url) or time.sleep(0.01) or 200):
            http_load.run(["a", "b"], b"", rate=10, duration=1, parallel=4, timeout=1)
            self.assertEqual((seen.count("a"), seen.count("b")), (5, 5))
            seen.clear()
            http_load.run(["a", "b"], b"", rate=None, duration=1, parallel=2, timeout=1)
        self.assertTrue(0.8 < seen.count("a") / seen.count("b") < 1.25)

    def test_minutes(self):
        rows = [dict(second=59, completed_second=end, latency_ms=ms, status=200)
                for end, ms in [(60.1, 1200), (59.1, 200)]]
        rows.append(dict(second=60, status="client-capacity"))
        self.assertEqual(http_load.summarize(rows, 62), [
            dict(second=0, offered=2, errors=0, completed_per_second=1/60,
                 p50_ms=700, p90_ms=1100, p99_ms=1190),
            dict(second=60, offered=1, errors=1, completed_per_second=0.5,
                 p50_ms=None, p90_ms=None, p99_ms=None)])

    def test_multipart(self):
        body = http_load.multipart(b"t", [b"a", b"b"], [b"c", b"d"])
        self.assertEqual(body.count(b' name="refs"'), 2)
        self.assertEqual(body.count(b' name="masks"'), 2)
        self.assertIn(b' name="target"', body)
        self.assertIn(b"\r\n\r\nt\r\n", body)
        self.assertTrue(body.endswith(f"--{http_load.BOUNDARY}--\r\n".encode()))


class BusyHandler(Handler):
    """前兩次回 429，之後成功。"""
    rejections = 2

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        rejected = BusyHandler.rejections > 0
        BusyHandler.rejections -= 1
        self.send_response(429 if rejected else 200)
        self.end_headers()


class EarlyRejectHandler(BusyHandler):
    """與 Rust 服務相同，拒絕時不讀取請求內容。"""
    rejections = 2

    def handle_expect_100(self):
        return True

    def do_POST(self):
        if EarlyRejectHandler.rejections > 0:
            EarlyRejectHandler.rejections -= 1
            self.close_connection = True
            self.send_response(429)
        else:
            self.send_response_only(100)
            self.end_headers()
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
        self.end_headers()


class AdmissionTests(unittest.TestCase):
    def serve(self, server):
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}/infer"

    def test_closed_loop_retries_busy_responses_within_one_request(self):
        url = self.serve(ThreadingHTTPServer(("127.0.0.1", 0), BusyHandler))
        rows = http_load.run(url, b"test", rate=None, duration=1, parallel=1, timeout=2)
        self.assertEqual([row["attempts"] for row in rows[:2]], [3, 1])
        self.assertEqual({row["status"] for row in rows}, {200})
        self.assertGreaterEqual(rows[0]["latency_ms"], 2000 * http_load.BACKOFF)

    def test_closed_loop_sees_a_rejection_sent_before_the_body_is_read(self):
        url = self.serve(ThreadingHTTPServer(("127.0.0.1", 0), EarlyRejectHandler))
        rows = http_load.run(url, bytes(16 * 1024**2), rate=None, duration=1, parallel=1, timeout=2)
        self.assertEqual([(row["status"], row["attempts"]) for row in rows[:2]], [(200, 3), (200, 1)])

    def test_python_service_rejects_before_asking_for_the_body(self):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def infer(*_):
            entered.set()
            release.wait(5)
            return {"mask": [True]}

        server = http_service.server(0, 1, infer)
        url = self.serve(server)
        body = http_load.multipart(b"t", [b"r"], [b"m"])
        threading.Thread(target=http_load.run, args=(url, body), daemon=True,
                         kwargs=dict(rate=1, duration=1, parallel=1, timeout=5)).start()
        self.assertTrue(entered.wait(5))
        with socket.create_connection(server.server_address, timeout=1) as client:
            client.sendall(b"POST /infer HTTP/1.1\r\nHost: test\r\nContent-Length: 4\r\n"
                           b"Expect: 100-continue\r\n\r\n")
            try:
                reply = client.recv(64)
            except TimeoutError:
                reply = b""
        self.assertIn(b" 429 ", reply)

    def test_untimed_post_returns_status_and_body(self):
        url = self.serve(http_service.server(0, 1, lambda *_: b'{"mask":[true]}'))
        body = http_load.multipart(b"t", [b"r"], [b"m"])
        self.assertEqual(http_load.post_response(url, body, 2), (200, b'{"mask":[true]}'))
        self.assertEqual(http_load.post_response(url, b"", 2)[0], 400)

    def test_python_service_sends_encoded_bodies_unchanged(self):
        url = self.serve(http_service.server(0, 1, lambda *_: b'{"mask":[true]}'))
        from urllib.request import Request, urlopen
        body = http_load.multipart(b"t", [b"r"], [b"m"])
        with urlopen(Request(url, data=body, headers={"Content-Type": http_load.CONTENT_TYPE}), timeout=2) as reply:
            self.assertEqual(reply.read(), b'{"mask":[true]}')

    def test_python_service_rejects_a_second_inference_like_rust(self):
        seen = []

        def infer(target, refs, masks):
            seen.append((target, refs, masks))
            time.sleep(0.3)
            return {"mask": [True]}

        url = self.serve(http_service.server(0, 1, infer))
        body = http_load.multipart(b"t", [b"r"], [b"m"])
        rows = http_load.run(url, body, rate=20, duration=1, parallel=4, timeout=2)
        statuses = [row["status"] for row in rows if row["status"] != "client-capacity"]
        self.assertEqual(set(statuses), {200, 429})
        self.assertEqual(seen[0], (b"t", [b"r"], [b"m"]))
        wrong = http_load.run(url, http_load.multipart(b"t", [], []), rate=1, duration=1, parallel=1, timeout=2)
        self.assertEqual(wrong[0]["status"], 400)


class HttpRunnerTests(unittest.TestCase):
    def test_plan_alternates_services_over_three_rounds(self):
        services = http_runner.plan()
        self.assertEqual(len(services), 24)
        for first, second in zip(services[::2], services[1::2]):
            self.assertEqual(first[:3], second[:3])
            self.assertEqual({first[3], second[3]}, {"python", "rust"})
        self.assertEqual({row[3] for row in services[::8]}, {"python", "rust"})

    def test_worker_plan_compares_three_versions_per_round(self):
        services = http_runner.worker_plan()
        for ep in ("cuda", "tensorrt"):
            for workers in (2, 4):
                for pair in (1, 2, 3):
                    self.assertEqual({row[3] for row in services if row[:3] == (pair, ep, workers)},
                                     {"baseline", "optimized", "rust"})
        self.assertEqual(len(services), 36)

    def test_each_worker_listens_on_its_own_port(self):
        from pathlib import Path
        rows = http_runner.fleet("cuda", 1, "optimized", 2, Path("/m"), Path("/b"))
        self.assertEqual([bind for _, bind in rows], ["127.0.0.1:18888", "127.0.0.1:18889"])
        self.assertEqual([command[command.index("--port") + 1] for command, _ in rows], ["18888", "18889"])
        self.assertTrue(all("--optimized" in command for command, _ in rows))
        rust = http_runner.fleet("cuda", 1, "rust", 2, Path("/m"), Path("/b"))
        self.assertEqual([command[0] for command, _ in rust], ["/b/seggpt-http"] * 2)

    def test_shared_rate_is_eighty_percent_of_the_slower_service(self):
        self.assertEqual(http_runner.shared_rate({"python": 2.5, "rust": 3.0}), 2.0)
        with self.assertRaises(ValueError):
            http_runner.shared_rate({"python": 0, "rust": 3.0})

    def test_service_commands_share_the_model_directory_and_port(self):
        from pathlib import Path
        python = http_runner.service("tensorrt", 2, "python", Path("/m"), Path("/b"))
        rust = http_runner.service("tensorrt", 2, "rust", Path("/m"), Path("/b"))
        self.assertEqual(python[python.index("--model") + 1], "/m/instance_n2_ctx.onnx")
        self.assertEqual(rust, ["/b/seggpt-http", "--tensorrt-context", "/m", "instance", "2"])
        self.assertEqual(http_runner.service("cuda", 1, "rust", Path("/m"), Path("/b"))[1:3], ["--ep", "cuda"])


class ParserTests(unittest.TestCase):
    def test_split_preserves_interleaved_binary_fields(self):
        self.assertTrue(hasattr(http_service, "parse_split"))
        boundary = http_load.BOUNDARY
        data = b"\xff\r\n--\x00--" + boundary.encode() + b"\r\n--" + boundary.encode() + b"x\r\n"
        fields = [("masks", data), ("refs", b"a"), ("target", data), ("refs", data), ("masks", b"b")]
        body = b"".join(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n'.encode()
                        + value + b"\r\n" for key, value in fields) + f"--{boundary}--\r\n".encode()
        mime = f'multipart/form-data; boundary="{boundary}"'
        self.assertEqual(http_service.parse_split(mime, body, 2), http_service.parse(mime, body, 2))
        with self.assertRaises(ValueError):
            http_service.parse_split(mime, body, 1)

    def test_split_changes_only_the_parser(self):
        from pathlib import Path
        args = (2, Path("/m"), Path("/b"))
        optimized = http_runner.fleet("cuda", 1, "optimized", *args)
        self.assertEqual(http_runner.fleet("cuda", 1, "split", *args),
                         [(cmd + ["--split-multipart"], address) for cmd, address in optimized])

    def test_parser_plan_rotates_versions_and_separates_rates(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as root, patch("sys.argv", ["runner", root, root, root, root, "--parser"]), \
                patch.object(http_runner.telemetry, "big_cores", return_value={2}), \
                patch.object(http_runner.telemetry, "Sampler"), patch.object(http_runner, "wait_quiet", return_value={}), \
                patch.object(http_runner, "request", return_value=b""), patch.object(http_runner, "wait_ready"), \
                patch.object(http_runner.subprocess, "Popen"), patch("builtins.print"), \
                patch.object(http_runner, "drive", return_value={"minutes": [{"completed_per_second": 10}]}):
            rates = Path(root) / "http-rates.json"
            rates.write_text('{"cuda-n1-w2": {}}')
            try:
                http_runner.main()
            except SystemExit as error:
                self.fail(error)
            records = json.loads(rates.read_text())
            self.assertEqual(records.pop("cuda-n1-w2"), {})
            self.assertEqual(len(records), 4)
            self.assertEqual(len(list(Path(root).glob("*/result.json"))), 72)
            for ep in ("cuda", "tensorrt"):
                for workers in (1, 2):
                    for pair in (1, 2, 3):
                        for version in ("optimized", "split", "rust"):
                            for load, parallel, rate in (("closed", workers, None), ("open", workers * 4, 8)):
                                name = f"http-parser-{ep}-n1-w{workers}-{load}-p{pair}-{version}"
                                row = json.loads((Path(root) / name / "result.json").read_text())
                                self.assertEqual((row["cell"]["suite"], row["parallel"], row["rate"]),
                                                 ("http-parser", parallel, rate))
        plan = http_runner.worker_plan(parser=True)
        self.assertEqual([v for _, ep, w, v in plan if ep == "cuda" and w == 1][::3],
                         ["optimized", "split", "rust"])
