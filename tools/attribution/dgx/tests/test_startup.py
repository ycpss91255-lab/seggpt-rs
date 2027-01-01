from pathlib import Path
import unittest

from tools.attribution.dgx import startup


class StartupTest(unittest.TestCase):
    def test_commands_are_timed_every_round_in_rotating_order(self):
        calls = []
        ticks = iter(range(100))
        report = startup.measure({"a": ["a"], "b": ["b"]}, 2, calls.append, lambda: next(ticks))
        self.assertEqual(calls, [["a"], ["b"], ["b"], ["a"]])
        self.assertEqual(report, {"a": [1000, 1000], "b": [1000, 1000]})

    def test_controls_add_one_import_to_the_bare_interpreter(self):
        commands = startup.commands(Path("/b"))
        self.assertEqual(commands["python"][-1], "pass")
        self.assertEqual({name: commands[name][-1] for name in ("numpy", "cv2", "onnxruntime")},
                         {name: f"import {name}" for name in ("numpy", "cv2", "onnxruntime")})
        self.assertEqual(commands["rust"], ["/b/seggpt-http", "--help"])

    def test_isolated_and_single_thread_controls(self):
        commands = startup.commands(Path("/b"))
        self.assertIn("isolated", commands)
        self.assertEqual(commands["isolated"][1:], ["-I", "-S", "-c", "pass"])
        self.assertEqual(commands["openblas1"], commands["numpy"])

    def test_openblas_limit_applies_only_to_the_numpy_control(self):
        from unittest.mock import Mock

        run = Mock()
        startup.measure({"numpy": ["numpy"], "openblas1": ["numpy"]}, 1, run)
        self.assertEqual(run.call_args_list[0].kwargs, {})
        self.assertEqual(run.call_args_list[1].kwargs["env"]["OPENBLAS_NUM_THREADS"], "1")
