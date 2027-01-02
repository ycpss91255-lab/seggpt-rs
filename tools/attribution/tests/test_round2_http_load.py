import unittest

from tools.attribution import round2_http_load


class LoadTest(unittest.TestCase):
    def test_scheduled_requests_include_capacity_drops_in_error_rate(self):
        rows = [{"second": 0.2, "status": 200, "latency_ms": 20, "completed_second": 0.22},
                {"second": 0.3, "status": "client-capacity"},
                {"second": 60.0, "status": 500, "latency_ms": 40, "completed_second": 60.04}]
        result = round2_http_load.summarize(rows, 120)
        self.assertEqual(result[0]["offered"], 2)
        self.assertEqual(result[0]["errors"], 1)
        self.assertEqual(result[0]["p50_ms"], 20)
        self.assertEqual(result[1]["errors"], 1)
        self.assertIsNone(result[1]["p50_ms"])

    def test_multipart_keeps_reference_fields_repeated(self):
        value = round2_http_load.multipart(b"target", [b"ref", b"ref"], [b"mask", b"mask"])
        self.assertEqual(value.count(b'name="refs"'), 2)
        self.assertTrue(value.endswith(b"--seggpt-i31--\r\n"))

    def test_closed_loop_replenishes_after_errors_and_stops_at_deadline(self):
        from unittest.mock import MagicMock, patch
        from threading import Barrier, local
        clock = local()
        barrier = Barrier(2, timeout=3)

        def request(payload, timeout):
            barrier.wait()
            clock.now = getattr(clock, "now", 0) + 0.5
            if clock.now == 0.5:
                raise TimeoutError()
            response = MagicMock()
            response.__enter__.return_value.status = 200
            return response

        with patch.object(round2_http_load, "monotonic", lambda: getattr(clock, "now", 0)), \
                patch.object(round2_http_load, "urlopen", side_effect=request):
            try:
                rows = round2_http_load.run("http://test/infer", b"x", rate=None, duration=1,
                                            parallel=2, timeout=1)
            except TypeError as error:
                self.fail(f"無固定併發模式 {error}")
        self.assertEqual([r["second"] for r in rows], [0, 0, 0.5, 0.5])
        self.assertEqual([r["status"] for r in rows], ["timeout", "timeout", 200, 200])
        self.assertEqual([r["latency_ms"] for r in rows], [500] * 4)

    def test_rate_mode_rejects_nonfinite_timeout_and_invalid_capacity(self):
        from unittest.mock import patch
        for parallel, timeout in ((1, float("nan")), (0, 1)):
            with patch.object(round2_http_load, "urlopen"), self.assertRaises(ValueError):
                round2_http_load.run("http://test/infer", b"x", rate=1, duration=1, parallel=parallel,
                                     timeout=timeout)

    def test_driver_distributes_dispatched_requests_round_robin(self):
        from unittest.mock import patch, MagicMock
        clock = [0]
        urls = ["http://test-a/infer", "http://test-b/infer"]
        def send(payload, timeout):
            clock[0] += 0.25
            response = MagicMock()
            response.__enter__.return_value.status = 200
            return response
        with patch.object(round2_http_load, "monotonic", lambda: clock[0]), \
                patch.object(round2_http_load, "urlopen", side_effect=send) as transport:
            try:
                rows = round2_http_load.run(urls, b"x", rate=None, duration=1, parallel=1, timeout=1)
            except ValueError as error:
                self.fail(f"不接受多個 worker {error}")
        self.assertEqual([call.args[0].full_url for call in transport.call_args_list], urls * 2)
        self.assertEqual([row["worker"] for row in rows], [0, 1, 0, 1])

    def test_readiness_checks_every_worker(self):
        from unittest.mock import patch
        self.assertTrue(hasattr(round2_http_load, "wait_ready"))
        with patch.object(round2_http_load, "urlopen") as request:
            round2_http_load.wait_ready(["http://test-a/infer", "http://test-b/infer"])
            self.assertEqual([call.args[0] for call in request.call_args_list],
                             ["http://test-a/healthz", "http://test-b/healthz"])

    def test_latency_distribution_and_in_window_throughput_use_distinct_denominators(self):
        rows = [{"second": 0, "status": 200, "latency_ms": 20, "completed_second": 0.02},
                {"second": 1, "status": "client-capacity"},
                {"second": 2, "status": "timeout", "latency_ms": 100, "completed_second": 2.1},
                {"second": 9.99, "status": 200, "latency_ms": 40, "completed_second": 10.03}]
        stats, = round2_http_load.summarize(rows, 10)
        self.assertEqual(stats.get("dispatched"), 3)
        self.assertEqual(stats["capacity_drops"], 1)
        self.assertEqual(stats["successful"], 2)
        self.assertEqual(stats["completed"], 1)
        self.assertEqual(stats["errors"], 2)
        self.assertEqual(stats["completed_per_second"], 0.1)
        self.assertEqual(stats["p50_ms"], 30)
        self.assertEqual(stats["p90_ms"], 38)
        self.assertAlmostEqual(stats["p99_ms"], 39.8)

    def test_incomplete_response_is_a_transport_error(self):
        from http.client import IncompleteRead
        from unittest.mock import patch
        with patch.object(round2_http_load, "urlopen", side_effect=IncompleteRead(b"")), \
                patch.object(round2_http_load, "sleep"):
            try:
                rows = round2_http_load.run("http://test/infer", b"x", rate=1, duration=1,
                                            parallel=1, timeout=1)
            except IncompleteRead:
                self.fail("回應中斷造成負載程序退出")
        self.assertEqual(rows[0]["status"], "transport-error")
