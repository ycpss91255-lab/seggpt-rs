import ctypes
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
