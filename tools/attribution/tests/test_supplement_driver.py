from importlib.util import find_spec
from pathlib import Path
import unittest


class SupplementDriverTest(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(find_spec("tools.attribution.supplement_driver"))
        from tools.attribution import supplement_driver
        self.driver = supplement_driver

    def test_pairs_share_trim_and_alternate_order(self):
        steps = [step for step in self.driver.plan() if step.n == 1]
        first_pair = [step for step in steps if step.configuration in ("eager", "cuda")
                      and step.allocator == "trim" and step.comparison == "engine"]
        self.assertEqual([(step.round, step.configuration) for step in first_pair], [
            (0, "eager"), (0, "cuda"), (1, "cuda"), (1, "eager"),
            (2, "eager"), (2, "cuda"), (3, "cuda"), (3, "eager"),
        ])
        self.assertEqual(len({step.name for step in steps}), len(steps))

    def test_command_uses_readonly_inputs_local_label_and_nice(self):
        step = next(step for step in self.driver.plan() if step.configuration == "eager" and step.round)
        path = Path("/workspace")
        command = self.driver.command(step, path, path / "contexts", path / "supplement",
                                      path / "result")
        self.assertIn("seggpt.local=i31", command)
        self.assertIn("/dev/dxg", command)
        self.assertIn("/workspace/model:/model:ro", command)
        self.assertIn("LD_LIBRARY_PATH=/usr/lib/wsl/lib", command)
        self.assertIn("--measure", command)
        self.assertEqual(command[command.index("--entrypoint") + 1], "nice")
