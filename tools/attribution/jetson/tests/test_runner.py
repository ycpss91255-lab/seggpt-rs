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

    def test_selection_filters_ep_n_and_modes_without_reordering_pairs(self):
        steps = [("cuda", 1, "warm", 1, "python"), ("cuda", 1, "warm", 1, "rust"),
                 ("cuda", 1, "cold", 1, "python"), ("cuda", 1, "sustain", 1, "rust"),
                 ("cuda", 8, "warm", 2, "rust"), ("tensorrt", 8, "warm", 2, "python")]
        self.assertEqual(runner.select(steps), steps)
        self.assertEqual(runner.select(steps, modes={"warm", "cold"}, ns={1}),
                         steps[:3])
        self.assertEqual(runner.select(steps, ep="cuda", ns={1, 8}, modes={"warm"}),
                         [steps[0], steps[1], steps[4]])
