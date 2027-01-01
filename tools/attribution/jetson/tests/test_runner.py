import unittest

from tools.attribution.jetson import runner


class RunnerTest(unittest.TestCase):
    def test_rejects_partial_interrupted_and_short_sustained_attempts(self):
        def events(count, finish):
            return [{"event": "ready", "time": 0}, {"event": "begin", "time": 1},
                    *[{"event": "sample", "time": 1 + idx} for idx in range(count)],
                    {"event": "done", "time": finish}]

        self.assertTrue(runner.complete("warm", 0, events(100, 101)))
        self.assertFalse(runner.complete("warm", 0, events(99, 101)))
        self.assertFalse(runner.complete("warm", 137, events(100, 101)))
        self.assertTrue(runner.complete("cold", 0, events(1, 2)))
        self.assertTrue(runner.complete("long", 0, events(1000, 1001)))
        self.assertFalse(runner.complete("long", 0, events(999, 1001)))
        stages = [{"event": "stage", "name": name, "time": 0} for name in ("decode", "session")]
        self.assertTrue(runner.complete("cold", 0, stages + events(1, 2)))
        self.assertFalse(runner.complete("sustain", 0, events(500, 599)))
        self.assertTrue(runner.complete("sustain", 0, events(601, 601)))
        self.assertFalse(runner.complete("cold", 0, events(1, 2)[1:]))

    def test_clock_windows_retains_only_a_fresh_acknowledgement(self):
        self.assertFalse(runner.fresh_ack(20, 19, False))
        self.assertFalse(runner.fresh_ack(20, 21, True))
        self.assertTrue(runner.fresh_ack(20, 21, False))

    def test_host_telemetry_line_preserves_timestamp_and_fields(self):
        self.assertEqual(runner.host_reading("125.12345\tRAM 1/2MB VDD_IN 40000mW/39000mW\n"),
                         {"time": 125.12345, "tegrastats": "RAM 1/2MB VDD_IN 40000mW/39000mW"})
        self.assertIsNone(runner.host_reading("diagnostic without a timestamp\n"))
