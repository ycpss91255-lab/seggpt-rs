import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from io import StringIO
from unittest.mock import patch

from tools.attribution import inference


class InferenceTest(unittest.TestCase):
    def test_worker_marks_only_recorded_iterations(self):
        events = []
        common = SimpleNamespace(load=lambda case: None, save_result=lambda *args: None)
        output = StringIO()
        output.write = lambda value: events.append(value.strip())
        with patch.object(inference, "predict", side_effect=lambda *args: (
                events.append("predict"), None, dict.fromkeys(inference.TIMING_KEYS, 1))):
            inference.run_cases(common, [{"id": "one", "refs": [1]}], lambda n: None,
                                Path("out"), warmup=1, samples=2, marker_stream=output)
        self.assertEqual([event for event in events if event],
                         ["predict", "I31_INFERENCE_BEGIN", "predict", "predict", "I31_INFERENCE_END"])
    def test_cpu_provider_uses_reference_model_and_no_gpu_provider(self):
        self.assertEqual(inference.session_config(Path("/models"), 2, "cpu"),
                         (Path("/models/seggpt_n2.onnx"), ["CPUExecutionProvider"]))

    def test_end_to_end_passes_preprocessed_input_and_target_shape(self):
        calls = []
        target = SimpleNamespace(shape=(17, 31, 3))
        prepared = {"images": object(), "masks": object()}
        prediction = object()
        common = SimpleNamespace(
            inputs=lambda *images: calls.append(("pre", images)) or prepared,
            postprocess=lambda pred, shape: calls.append(("post", pred, shape)) or "mask",
        )
        session = SimpleNamespace(
            run=lambda names, feeds: calls.append(("run", names, feeds)) or [prediction],
        )
        mask, pred, timing = inference.predict(common, session, (target, ["ref"], ["label"]))
        self.assertEqual((mask, pred), ("mask", prediction))
        self.assertEqual(calls, [
            ("pre", (target, ["ref"], ["label"])),
            ("run", ["pred"], prepared),
            ("post", prediction, target.shape),
        ])
        self.assertGreaterEqual(timing["end_to_end_ms"], timing["session_ms"])
        with patch.object(inference, "perf_counter", side_effect=(1.0, 1.125, 1.375, 1.875)):
            _, _, staged = inference.predict(common, session, (target, ["ref"], ["label"]))
        self.assertEqual(staged, {"preprocess_ms": 125, "session_ms": 250,
                                  "postprocess_ms": 500, "end_to_end_ms": 875})

    def test_groups_cases_by_prompt_count_and_saves_only_recorded_samples(self):
        cases = [{"id": "one", "refs": [1]}, {"id": "two", "refs": [1, 2]},
                 {"id": "another", "refs": [1]}]
        sessions = []
        saved = []
        common = SimpleNamespace(
            load=lambda case: (SimpleNamespace(shape=(1, 1)), case["refs"], []),
            inputs=lambda *images: len(images[1]),
            postprocess=lambda pred, shape: pred,
            save_result=lambda destination, case, mask, pred, timing: saved.append(
                (destination, case["id"], pred, timing)),
        )
        def session_factory(n):
            sessions.append(n)
            return SimpleNamespace(run=lambda names, feeds: [feeds])

        inference.run_cases(common, cases, session_factory, Path("out"), warmup=1, samples=2)
        self.assertEqual(sessions, [1, 2])
        self.assertEqual([(case, pred) for _, case, pred, _ in saved],
                         [("one", 1), ("another", 1), ("two", 2)])
        self.assertEqual([len(timing["session_ms"]) for _, _, _, timing in saved], [2, 2, 2])
        self.assertEqual([len(timing["preprocess_ms"]) for _, _, _, timing in saved], [2, 2, 2])
        self.assertEqual([len(timing["postprocess_ms"]) for _, _, _, timing in saved], [2, 2, 2])

    def test_gpu_configs_match_rust_and_select_external_contexts(self):
        models = Path("/models")
        for ep, tf32 in (("cuda", "0"), ("cuda-tf32", "1")):
            try:
                path, providers = inference.session_config(models, 8, ep)
            except ValueError as error:
                self.fail(str(error))
            self.assertEqual(path, models / "seggpt_n8.onnx")
            self.assertEqual(providers, [("CUDAExecutionProvider", {
                "use_tf32": tf32, "arena_extend_strategy": "kSameAsRequested",
                "cudnn_conv_algo_search": "HEURISTIC", "cudnn_conv_use_max_workspace": "0",
                "gpu_mem_limit": str(15 * 1024**3),
            })])
        self.assertEqual(inference.session_config(models, 4, "tensorrt-context"),
                         (models / "seggpt_n4.onnx", [
                             "TensorrtExecutionProvider",
                             ("CUDAExecutionProvider", {"use_tf32": "0",
                                                        "arena_extend_strategy": "kSameAsRequested",
                                                        "cudnn_conv_algo_search": "HEURISTIC"}),
                         ]))

    def test_n8_arena_limit_can_be_raised_for_unified_memory_boards(self):
        models = Path("/models")
        with patch.dict(os.environ, {"SEGGPT_N8_ARENA_BYTES": str(28 * 1024**3)}):
            _, providers = inference.session_config(models, 8, "cuda")
            self.assertEqual(providers[0][1]["gpu_mem_limit"], str(28 * 1024**3))
            _, providers = inference.session_config(models, 4, "cuda")
            self.assertNotIn("gpu_mem_limit", providers[0][1])
        for invalid in ("0", "-1", "many"):
            with patch.dict(os.environ, {"SEGGPT_N8_ARENA_BYTES": invalid}), self.assertRaises(ValueError):
                inference.session_config(models, 8, "cuda")

    def test_sweep_builds_exactly_one_case_for_the_requested_n(self):
        cases = [{"id": "bike", "target": "target.png", "refs": ["first", "second"]}]
        self.assertEqual(inference.select_cases(cases, 4), [
            {"id": "sweep-n4", "target": "target.png", "refs": ["first"] * 4},
        ])
        self.assertEqual(inference.select_cases(cases, None), cases)
