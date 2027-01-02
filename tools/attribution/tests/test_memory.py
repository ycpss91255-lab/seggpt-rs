from io import StringIO
import sys
import unittest

from tools.attribution import memory
from tools.deploy_quant.measure import measure


class MemoryTest(unittest.TestCase):
    def test_trim_is_between_session_load_and_idle_marker(self):
        events = []

        class Markers(StringIO):
            def write(self, value):
                if value.strip():
                    events.append(value.strip())
                return super().write(value)

        process = lambda session: events.append(f"infer:{session}")
        memory.first_inference(
            lambda: events.append("load") or "session", process,
            trim=lambda: events.append("trim"),
            input_stream=StringIO("RUN\nEXIT\n"), output_stream=Markers(),
        )
        self.assertEqual(events, ["load", "trim", "IDLE", "INFER", "infer:session", "DONE"])

    def test_existing_sampler_records_idle_and_inference_peak_of_worker(self):
        command = [sys.executable, "-c", """
from tools.attribution.memory import first_inference
def run(session):
    session.append(bytearray(8 * 1024 * 1024))
first_inference(list, run, trim=lambda: None)
"""]
        try:
            result = measure(command, timeout=5)
        except RuntimeError as error:
            self.fail(str(error))
        self.assertGreater(result["idle_rss_bytes"], 0)
        self.assertGreater(result["inference_peak_rss_bytes"], result["idle_rss_bytes"])
        self.assertGreaterEqual(result["first_inference_seconds"], result["inference_seconds"])
        window = result["inference_window"]
        self.assertEqual(window["inferences"], 1)
        self.assertAlmostEqual(window["end_unix_seconds"] - window["start_unix_seconds"],
                               result["inference_seconds"], places=5)

    def test_cli_exposes_single_case_rss_worker(self):
        from subprocess import check_output
        help_text = check_output([sys.executable, "-m", "tools.attribution.inference", "--help"],
                                 text=True)
        self.assertIn("--measure-case", help_text)
