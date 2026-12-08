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
