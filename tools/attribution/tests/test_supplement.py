from importlib.util import find_spec
from pathlib import Path
from types import SimpleNamespace
import unittest


class SupplementTest(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(find_spec("tools.attribution.supplement"))
        from tools.attribution import supplement
        self.module = supplement

    def test_eager_adapter_preserves_order_and_returns_host_output(self):
        events = []

        def from_numpy(value):
            return SimpleNamespace(to=lambda device: events.append((value, device)) or value)

        prediction = SimpleNamespace(
            cpu=lambda: events.append("cpu") or SimpleNamespace(numpy=lambda: "host")
        )
        session = self.module.EagerSession(
            from_numpy, lambda *args: events.append(args) or prediction, "cuda",
        )
        self.assertEqual(session.run(["pred"], {"masks": "m", "images": "i"}), ["host"])
        self.assertEqual(events, [("i", "cuda"), ("m", "cuda"), ("i", "m"), "cpu"])

    def test_external_direct_keeps_cuda_fp32_and_disables_fallback(self):
        config = {}
        calls = []
        session = SimpleNamespace(
            get_providers=lambda: ["CUDAExecutionProvider"],
            disable_fallback=lambda: calls.append("disabled"),
        )

        def create(path, *, sess_options, providers):
            calls.append((path, sess_options, providers))
            return session

        ort = SimpleNamespace(
            SessionOptions=lambda: SimpleNamespace(add_session_config_entry=config.__setitem__),
            InferenceSession=create,
        )
        self.assertIs(self.module.ort_session(ort, Path("/external"), 1, "external-direct"), session)
        self.assertEqual(config, {
            "session.disable_cpu_ep_fallback": "1",
            "session.use_external_initializer_file_buffers_directly": "1",
        })
        self.assertEqual(calls[0][0], "/external/seggpt_n1.onnx")
        self.assertEqual(calls[0][2], [("CUDAExecutionProvider", {"use_tf32": "0"})])
        self.assertEqual(calls[1], "disabled")
