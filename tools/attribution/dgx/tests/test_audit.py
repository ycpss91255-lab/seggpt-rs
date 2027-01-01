from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import unittest

from tools.attribution.dgx import audit


class AuditTest(unittest.TestCase):
    def test_maps_select_each_engine_library_once(self):
        maps = """\
1000-2000 r-xp 0 00:01 7 /opt/ort/libonnxruntime_providers_cuda.so
2000-3000 r--p 0 00:01 7 /opt/ort/libonnxruntime_providers_cuda.so
3000-4000 r-xp 0 00:01 8 /usr/lib/libcudnn_ops.so.9.14.0
4000-5000 r-xp 0 00:01 9 /usr/lib/libc.so.6
5000-6000 rw-p 0 00:00 0 [heap]
6000-7000 r-xp 0 00:01 9 /x/onnxruntime_pybind11_state.so
"""
        self.assertEqual(audit.mapped(maps), [
            "/opt/ort/libonnxruntime_providers_cuda.so", "/usr/lib/libcudnn_ops.so.9.14.0",
            "/x/onnxruntime_pybind11_state.so"])

    def test_build_id_is_read_from_the_elf_note(self):
        note = struct.pack("<III", 4, 20, 3) + b"GNU\0" + bytes(range(20))
        with TemporaryDirectory() as root:
            library = Path(root) / "lib.so"
            library.write_bytes(b"\x7fELF" + b"\0" * 99 + note + b"rest")
            self.assertEqual(audit.build_id(library), bytes(range(20)).hex())
            library.write_bytes(b"\x7fELF" + b"\0" * 99)
            self.assertIsNone(audit.build_id(library))

    def test_shared_objects_include_every_mapped_library_once(self):
        maps = ("1-2 r-xp 0 00:01 7 /usr/lib/libc.so.6\n2-3 r--p 0 00:01 7 /usr/lib/libc.so.6\n"
                "3-4 r-xp 0 00:01 8 /x/core.abi3.so\n4-5 r--p 0 00:01 9 /m/model.onnx\n")
        self.assertEqual(audit.shared_objects(maps), ["/usr/lib/libc.so.6", "/x/core.abi3.so"])

    def test_profile_counts_node_providers_and_rejects_missing_evidence(self):
        events = [{"cat": "Node", "name": "a_kernel_time", "dur": 5, "args": {"provider": "CUDAExecutionProvider"}},
                  {"cat": "Node", "name": "b_kernel_time", "dur": 7, "args": {"provider": "CUDAExecutionProvider"}},
                  {"cat": "Node", "name": "b_fence_before", "args": {"provider": "CPU"}},
                  {"cat": "Session", "name": "model_run", "dur": 20}]
        self.assertEqual(audit.profile(events), {
            "nodes": {"CUDAExecutionProvider": 2}, "kernel_us": {"CUDAExecutionProvider": 12},
            "session_us": {"model_run": [20]}})
        with self.assertRaises(ValueError):
            audit.profile([])

    def test_session_options_are_read_from_the_runtime_log(self):
        log = ("Session Options { execution_mode:0 execution_order:DEFAULT enable_cpu_mem_arena:1 "
               "graph_optimization_level:99 intra_op_param:OrtThreadPoolParams { thread_pool_size: 0 } "
               "inter_op_param:OrtThreadPoolParams { thread_pool_size: 1 } }")
        self.assertEqual(audit.session_options(log), {
            "execution_mode": 0, "enable_cpu_mem_arena": 1, "graph_optimization_level": 99,
            "intra_op_threads": 0, "inter_op_threads": 1})
        self.assertIsNone(audit.session_options("no options")["execution_mode"])

    def test_provider_options_are_compared_by_value_and_missing_keys_are_reported(self):
        python = {"CUDAExecutionProvider": {"device_id": "0", "use_tf32": "1", "gpu_mem_limit": "5"},
                  "CPUExecutionProvider": {}}
        rust = {"CUDAExecutionProvider": {"device_id": "0", "use_tf32": "0"}}
        self.assertEqual(audit.option_differences(python, rust), {
            "CUDAExecutionProvider": {"gpu_mem_limit": ["5", None], "use_tf32": ["1", "0"]}})
        self.assertEqual(audit.option_differences(python, python), {})
