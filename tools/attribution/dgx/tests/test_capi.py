import ctypes
import importlib.util
import unittest

from tools.attribution.dgx import capi


class CapiTest(unittest.TestCase):
    def test_options_become_parallel_utf8_arrays(self):
        keys, values, count = capi.pairs({"use_tf32": "1", "gpu_mem_limit": "5"})
        self.assertEqual(([*keys], [*values], count), ([b"use_tf32", b"gpu_mem_limit"], [b"1", b"5"], 2))

    def test_failed_status_raises_the_runtime_message_and_is_released(self):
        released = []
        message = ctypes.create_string_buffer(b"no kernel")

        def function(index, *_):
            return {capi.API["GetErrorMessage"]: lambda status: ctypes.addressof(message),
                    capi.API["ReleaseStatus"]: released.append}[index]

        capi.check(function, None)
        with self.assertRaisesRegex(RuntimeError, "no kernel"):
            capi.check(function, 7)
        self.assertEqual(released, [7])

    @unittest.skipUnless(importlib.util.find_spec("numpy"), "需要量測容器的 NumPy")
    def test_output_and_views_keep_the_ort_value_alive(self):
        import numpy as np

        released = []
        storage = np.ones(capi.OUTPUT_SHAPE, np.float32)
        session = capi.Session.__new__(capi.Session)
        session.session = session.memory = None
        session.function = lambda *_: lambda value: released.append(value.value)

        def call(name, *args):
            address = {"CreateTensorWithDataAsOrtValue": 1, "Run": 2, "GetTensorMutableData": storage.ctypes.data}
            ctypes.cast(args[-1], ctypes.POINTER(ctypes.c_void_p))[0] = address[name]

        session.call = call
        result = session.run({"images": storage})
        self.assertTrue(np.shares_memory(result, storage))
        view = result[0, 1:]
        del result
        self.assertEqual(released, [1])
        del view
        self.assertEqual(released, [1, 2])

    def test_shared_audit_reads_effective_options_and_marks_missing_data(self):
        from unittest.mock import patch
        from tools.attribution.jetson import worker

        text = ctypes.create_string_buffer(b"use_tf32=1;extra=a=b;empty=;")
        freed = []

        def call(name, *args):
            if name == "GetCUDAProviderOptionsAsString":
                args[-1]._obj.value = ctypes.addressof(text)
            if name == "GetTensorRTProviderOptionsAsString":
                raise RuntimeError("無法讀取")
            if name == "AllocatorFree":
                freed.append(args[-1].value)

        table = (ctypes.c_void_p * 300)()
        with patch.dict("os.environ", I48_AUDIT="1", ORT_DYLIB_PATH="unused"), \
                patch("ctypes.CDLL"), patch("ctypes.CFUNCTYPE", return_value=lambda _: lambda _: ctypes.addressof(table)), \
                patch.object(capi.Session, "call", side_effect=call), \
                patch.object(capi.Session, "function", return_value=lambda: b"build"):
            _, _, audit, _ = worker.open_shared_core("tensorrt", 1, "model")
        self.assertEqual(audit.get("build_info"), "build")
        options = audit["provider_options"]
        self.assertEqual(options["CUDAExecutionProvider"], {"use_tf32": "1", "extra": "a=b", "empty": ""})
        self.assertIn("unavailable", options["TensorrtExecutionProvider"])
        self.assertEqual(freed, [ctypes.addressof(text)])
