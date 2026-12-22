import unittest
from pathlib import Path

from tools.attribution import round2_trt_diagnostic


class DiagnosticTest(unittest.TestCase):
    def test_profiles_both_languages_at_small_and_large_prompt_counts(self):
        self.assertEqual([(step.language, step.n) for step in round2_trt_diagnostic.plan()],
                         [("python", 1), ("rust", 1), ("rust", 8), ("python", 8)])

    def test_points_profiles_at_the_container_output_mount(self):
        for step in round2_trt_diagnostic.plan():
            with self.subTest(language=step.language):
                command = round2_trt_diagnostic.command(
                    step, Path("data"), Path("models"), Path("contexts"), Path("out"), Path("cli")
                )
                self.assertIn("SEGGPT_ORT_PROFILE_PREFIX=/output/ort-profile", command)
                self.assertIn("seggpt.local=i31", command)
                self.assertEqual(command[command.index("--samples") + 1], "10")
                if step.language == "python":
                    self.assertIn("/round2/round2_trt_diagnostic.py", command)
