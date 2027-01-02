import unittest
from pathlib import Path
from tools.attribution import round2_m4


class CpuPlanTest(unittest.TestCase):
    def test_pairs_three_new_processes_per_prompt_count(self):
        runs = round2_m4.plan()
        self.assertEqual(len(runs), 12)
        self.assertEqual([step.language for repeat, step in runs if step.n == 1][::2],
                         ["python", "rust", "python"])

    def test_explicit_thread_settings_and_no_gpu_device(self):
        for language in ("python", "rust"):
            step = round2_m4.desktop.Run(language, "cpu", 1, 0)
            cmd = round2_m4.command(step, Path("data"), Path("models"), Path("out"), Path("cli"), 4)
            self.assertNotIn("--device", cmd)
            self.assertIn("seggpt.local=i31", cmd)
            if language == "rust":
                self.assertIn("SEGGPT_CPU_INTRA_THREADS=4", cmd)
            else:
                self.assertEqual(cmd[cmd.index("--threads") + 1], "4")
