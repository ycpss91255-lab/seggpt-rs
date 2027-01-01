import unittest

from tools.attribution.dgx import protocol


class ProtocolTest(unittest.TestCase):
    def test_timing_covers_every_provider_and_alternates_languages(self):
        cells = protocol.plan("timing")
        self.assertEqual({(c.ep, c.n) for c in cells}, {
            (ep, n) for ep in ("cuda", "cuda-tf32", "tensorrt") for n in (1, 2, 4, 8)})
        for first, second in zip(cells[::2], cells[1::2]):
            self.assertEqual(first._replace(language=second.language), second)
            self.assertEqual({first.language, second.language}, {"python", "rust"})
        leads = [c.language for c in cells[::2] if (c.ep, c.n, c.mode) == ("cuda", 1, "cold")]
        self.assertEqual(leads, ["python", "rust"] * 5)
        warm = [c for c in cells if c.mode == "warm" and c.language == "rust"]
        self.assertEqual({n: sum(c.n == n and c.ep == "cuda" for c in warm) for n in (1, 2, 4, 8)},
                         {1: 5, 2: 5, 4: 3, 8: 3})
        self.assertEqual(len({c.name for c in cells}), len(cells))

    def test_settings_apply_to_both_languages_and_leave_timing_uninstrumented(self):
        for language in ("python", "rust"):
            cell = protocol.Cell("timing", "cuda", 8, "warm", 1, language, "")
            self.assertEqual(protocol.environment(cell), {"I35_N8_ARENA_BYTES": str(24 * 1024**3)})
            faults = protocol.environment(cell._replace(suite="faults", n=1, variant="mmap"))
            self.assertEqual(faults, {"I48_FAULTS": "1", "MALLOC_MMAP_THRESHOLD_": "131072",
                                      "MALLOC_TRIM_THRESHOLD_": "131072"})
            threads = protocol.environment(cell._replace(suite="cpu", ep="cpu", n=1, variant="t10"))
            self.assertEqual(threads, {"I48_THREADS": "10"})

    def test_faults_compare_three_allocator_settings_over_three_rounds(self):
        cells = protocol.plan("faults")
        for ep in ("cuda", "tensorrt"):
            for n in (1, 8):
                for variant in ("default", "mmap", "retain"):
                    self.assertEqual([c.language for c in cells if (c.ep, c.n, c.variant) == (ep, n, variant)],
                                     ["python", "rust", "rust", "python", "python", "rust"])
        retain = next(c for c in cells if c.variant == "retain" and c.n == 1)
        self.assertEqual(protocol.environment(retain), {
            "I48_FAULTS": "1", "MALLOC_MMAP_MAX_": "0", "MALLOC_TRIM_THRESHOLD_": str(1024**3)})

    def test_ablation_rotates_python_variants_with_a_rust_reference(self):
        cells = protocol.plan("ablation")
        for n in (1, 4):
            rounds = [[c for c in cells if c.n == n and c.pair == pair] for pair in (1, 2, 3)]
            for group in rounds:
                self.assertEqual({c.variant for c in group}, {*protocol.VARIANTS, "rust"})
                self.assertEqual([c.variant for c in group if c.language == "rust"], ["rust"])
            self.assertEqual(len({group[0].variant for group in rounds}), 3)
        env = protocol.environment(next(c for c in cells if c.variant == "allocator-blob"))
        self.assertEqual(env["MALLOC_MMAP_THRESHOLD_"], "131072")
        self.assertEqual(env["I48_PREPROCESS"], "blob")

    def test_sustain_and_audit_are_single_prompt_pairs_for_all_gpu_providers(self):
        for suite, mode in (("sustain", "sustain"), ("audit", "cold")):
            cells = protocol.plan(suite)
            self.assertEqual(len(cells), 6)
            self.assertEqual({(c.n, c.mode) for c in cells}, {(1, mode)})
