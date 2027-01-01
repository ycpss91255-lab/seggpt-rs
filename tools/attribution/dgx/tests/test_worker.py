import importlib.util
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tools.attribution.dgx import worker


class WorkerVariantTest(unittest.TestCase):
    def test_each_switch_replaces_only_its_own_stage(self):
        for environ, changed in (({}, set()), ({"I48_PREPROCESS": "preallocated"}, {"inputs"}),
                                 ({"I48_POSTPROCESS": "fast"}, {"postprocess"}),
                                 ({"I48_PREPROCESS": "blob", "I48_POSTPROCESS": "fast"}, {"inputs", "postprocess"})):
            common = SimpleNamespace(inputs="baseline", postprocess="baseline")
            worker.install(common, environ, lambda _, name: name, lambda _: "fast")
            self.assertEqual({key for key, value in vars(common).items() if value != "baseline"}, changed)

    def test_opencv_is_replaced_by_an_empty_module_only_when_requested(self):
        with patch.dict(sys.modules):
            sys.modules.pop("cv2", None)
            worker.stub_opencv({})
            self.assertNotIn("cv2", sys.modules)
            worker.stub_opencv({"I48_STUB_CV2": "1"})
            self.assertFalse(hasattr(sys.modules["cv2"], "resize"))

    @unittest.skipUnless(importlib.util.find_spec("cv2"), "需要量測容器的 NumPy 與 OpenCV")
    def test_replayed_tensors_match_the_original_inputs(self):
        import numpy as np

        images = [np.zeros((2, 3, 3), np.uint8)] * 3
        made = {"images": np.ones((1, 2), np.float32), "masks": np.zeros((1, 2), np.float32)}
        common = SimpleNamespace(load=None, inputs=None)
        with TemporaryDirectory() as root:
            for key, value in {**made, "target": images[0]}.items():
                np.save(Path(root) / f"{key}.npy", value)
            worker.replay(common, Path(root))
            target, refs, masks = common.load({})
        actual = common.inputs(target, refs, masks)
        self.assertEqual(target.shape, (2, 3, 3))
        self.assertEqual({key: value.tobytes() for key, value in actual.items()},
                         {key: value.tobytes() for key, value in made.items()})

    def test_cv_threads_are_checked_and_omitted_for_stub(self):
        from unittest.mock import Mock
        from tools.attribution.jetson import worker as base

        self.assertTrue(hasattr(base, "cv_settings"))
        cv = Mock()
        cv.getNumThreads.return_value = 10
        self.assertEqual(base.cv_settings(cv, {}), {"cv_threads": 10})
        cv.setNumThreads.assert_not_called()
        self.assertEqual(base.cv_settings(SimpleNamespace(), {}), {})
        with self.assertRaises(RuntimeError):
            base.cv_settings(cv, {"I48_CV_THREADS": "1"})
        cv.setNumThreads.assert_called_once_with(1)
        cv.getNumThreads.return_value = 1
        self.assertEqual(base.cv_settings(cv, {"I48_CV_THREADS": "1"}), {"cv_threads": 1})

    def test_interpreter_timestamp_precedes_harness_imports(self):
        from tools.attribution.jetson import worker as base

        self.assertTrue(hasattr(worker, "INTERPRETER"))
        with patch.object(base, "event") as emit, patch.object(sys, "argv", ["worker", "cuda", "1", "cold", "model"]):
            with patch.dict(sys.modules, {"numpy": None}), self.assertRaises(ModuleNotFoundError):
                worker.main()
        self.assertEqual([call.kwargs["name"] for call in emit.call_args_list], ["interpreter", "harness"])
        self.assertEqual(emit.call_args_list[0].kwargs["time"], worker.INTERPRETER)

    def test_lazy_import_skips_statistics_and_fault_tools(self):
        import os
        import subprocess

        probe = """
import sys
before = set(sys.modules)
from tools.attribution.dgx import worker
for name in set(sys.modules) - before:
    print(name)
"""
        output = subprocess.check_output([sys.executable, "-c", probe],
                                         env={**os.environ, "I48_LAZY": "1"}, text=True)
        modules = set(output.splitlines())
        self.assertFalse(modules & {"tools.attribution.jetson.protocol", "resource", "statistics"})
