import unittest

from tools.attribution import round2_ort_profile


class ProfileTests(unittest.TestCase):
    def test_lists_node_assignments_and_copy_durations_without_counting_fences(self):
        events = [
            {"cat": "Node", "name": "TRTKernel_kernel_time", "dur": 100,
             "args": {"provider": "TensorrtExecutionProvider", "op_name": "TRTKernel"}},
            {"cat": "Node", "name": "copy_kernel_time", "dur": 12,
             "args": {"provider": "CUDAExecutionProvider", "op_name": "MemcpyFromHost"}},
            {"cat": "Node", "name": "copy_fence_before", "dur": 2},
            {"cat": "Session", "name": "model_run", "dur": 130},
            {"cat": "Node", "name": "copy_kernel_time", "dur": 16,
             "args": {"provider": "CUDAExecutionProvider", "op_name": "MemcpyFromHost"}},
        ]
        result = round2_ort_profile.summarize(events)
        self.assertEqual(result["assignments"], {
            "TRTKernel": ["TensorrtExecutionProvider"], "copy": ["CUDAExecutionProvider"],
        })
        self.assertEqual(result["copies_us"], {"MemcpyFromHost": [12, 16]})
        self.assertEqual(result["session_us"], {"model_run": [130]})

    def test_requires_node_events_with_provider_evidence(self):
        with self.assertRaisesRegex(ValueError, "provider"):
            round2_ort_profile.summarize([])
