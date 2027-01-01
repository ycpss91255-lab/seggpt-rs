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

    def test_sustain_is_a_single_prompt_pair_for_all_gpu_providers(self):
        cells = protocol.plan("sustain")
        self.assertEqual(len(cells), 6)
        self.assertEqual({(c.n, c.mode) for c in cells}, {(1, "sustain")})

    def test_audit_covers_every_option_threshold_in_both_languages(self):
        cells = protocol.plan("audit")
        self.assertEqual({(c.ep, c.n, c.language) for c in cells}, {
            (ep, n, language) for ep in protocol.PROVIDERS for n in (1, 4, 8) for language in ("python", "rust")})
        self.assertEqual({c.mode for c in cells}, {"cold"})

    def test_matrix_compares_rust_with_both_python_versions_in_every_round(self):
        cells = protocol.plan("matrix")
        for ep in protocol.PROVIDERS:
            for n in protocol.COUNTS:
                for pair in range(1, 6):
                    names = [c.variant for c in cells if (c.ep, c.n, c.pair) == (ep, n, pair)]
                    expected = {"baseline", "optimized", "rust", "rust-optimized"}
                    if pair <= 3:
                        expected.update(("pre", "post"))
                        if n in (1, 8):
                            expected.update(("rust-pre", "rust-post", "optimized-cv1"))
                    self.assertEqual((set(names), len(names)), (expected, len(expected)))
        first = [next(c.variant for c in cells if (c.ep, c.n, c.pair) == ("cuda", 1, pair)) for pair in (1, 2, 3)]
        self.assertEqual(len(set(first)), 3)
        self.assertEqual({c.mode for c in cells}, {"warm"})

    def test_each_control_changes_one_setting_and_shares_the_allocator(self):
        def settings(suite, variant, **fields):
            cell = next(c for c in protocol.plan(suite) if c.variant == variant)
            return protocol.environment(cell._replace(**fields))

        retained = protocol.RETAIN
        pre, post = {"I48_PREPROCESS": "preallocated"}, {"I48_POSTPROCESS": "fast"}
        for variant, extra in (("baseline", {}), ("rust", {}), ("pre", pre), ("post", post),
                               ("optimized", {**pre, **post})):
            self.assertEqual(settings("matrix", variant, n=1), {**retained, **extra})
        self.assertEqual(settings("core", "shared"), {**settings("core", "optimized"), "I48_CORE": "shared"})
        self.assertEqual(settings("tail", "optimized"), settings("matrix", "optimized", n=1))
        self.assertEqual(settings("startup", "baseline"), {})
        self.assertEqual(settings("startup", "pyc"), {
            "PYTHONDONTWRITEBYTECODE": "", "PYTHONPYCACHEPREFIX": "/ws/cache/pyc"})
        tensors = settings("startup", "tensors")
        self.assertEqual(settings("startup", "tensors-nocv2"), {**tensors, "I48_STUB_CV2": "1"})
        self.assertEqual(settings("boundary", "ortvalue"), {**retained, "I48_ORTVALUE": "1"})

    def test_only_the_core_placement_control_leaves_big_cores(self):
        self.assertEqual({c.variant: protocol.pinned(c) for c in protocol.plan("cores")},
                         {"t10-any": False, "t10-big": True})
        for suite in ("matrix", "core", "tail", "startup", "boundary"):
            self.assertTrue(all(protocol.pinned(c) for c in protocol.plan(suite)))
        for suite in ("timing", "ablation", "faults", "sustain", "audit", "cpu"):
            self.assertFalse(any(protocol.pinned(c) for c in protocol.plan(suite)))

    def test_shared_audit_changes_only_the_core(self):
        cells = protocol.plan("audit")
        shared = [c for c in cells if c.variant == "shared"]
        self.assertEqual(len(shared), 6)
        self.assertEqual({(c.ep, c.n) for c in shared}, {(ep, n) for ep in protocol.PROVIDERS for n in (1, 8)})
        for cell in shared:
            original = cell._replace(variant="")
            self.assertIn(original, cells)
            self.assertEqual(cell.language, "python")
            self.assertEqual(protocol.environment(cell), {**protocol.environment(original), "I48_CORE": "shared"})

    def test_rust_variants_use_the_same_switches_as_python(self):
        for suite in ("matrix", "core", "tail"):
            cells = protocol.plan(suite)
            self.assertIn("rust-optimized", {c.variant for c in cells})
            for cell in cells:
                if cell.variant.startswith("rust-"):
                    self.assertEqual(cell.language, "rust")
                    python = cell._replace(language="python", variant=cell.variant.removeprefix("rust-"))
                    self.assertEqual(protocol.environment(cell), protocol.environment(python))

    def test_core_and_tail_cover_every_version_and_round(self):
        for suite, variants in (("core", ("optimized", "shared", "rust-optimized")),
                                ("tail", ("baseline", "optimized", "rust", "rust-optimized"))):
            cells = protocol.plan(suite)
            expected = {(ep, n, pair, variant) for ep in protocol.PROVIDERS
                        for n in ((1, 8) if suite == "core" else (1,))
                        for pair in range(1, 1 + (3 if suite == "tail" else 5 if ep == "tensorrt" else 10))
                        for variant in variants if n == 1 or (pair <= 5 and variant != "rust-optimized")}
            self.assertEqual(len(cells), len(expected))
            self.assertEqual({(c.ep, c.n, c.pair, c.variant) for c in cells}, expected)

    def test_single_thread_adds_only_the_cv_setting(self):
        cell = protocol.plan("matrix")[0]._replace(variant="optimized")
        self.assertEqual(protocol.environment(cell._replace(variant="optimized-cv1")),
                         {**protocol.environment(cell), "I48_CV_THREADS": "1"})

    def test_startup_controls_and_combined_lower_bounds(self):
        cells = protocol.plan("startup")
        self.assertEqual(len(cells), 200)
        settings = {c.variant: protocol.environment(c) for c in cells}
        self.assertEqual(settings["openblas1"], {"OPENBLAS_NUM_THREADS": "1"})
        self.assertEqual(settings["isolated"], {})
        self.assertEqual(settings["lazy"], {"I48_LAZY": "1"})
        self.assertEqual(settings["lean"], {**settings["openblas1"], **settings["lazy"]})
        self.assertEqual(settings["tensors-lean"], {**settings["lean"], **settings["tensors-nocv2"]})
