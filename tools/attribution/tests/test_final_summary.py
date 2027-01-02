import csv
import io
import unittest

from tools.attribution import final_summary


DESKTOP_RELEASE = "https://github.com/example/seggpt-rs/releases/tag/data/desktop"
JETSON_RELEASE = "https://github.com/example/seggpt-rs/releases/tag/data/jetson"


def measurement(**changes):
    return {
        "category": "rust", "platform": "桌機", "metric": "p50 | latency",
        "conditions": "ORT CUDA, N=1", "baseline": 120, "candidate": 110,
        "unit": "ms", "effect": -10, "effect_unit": "ms",
        "ci_low": -12, "ci_high": -8, "ci_method": "paired bootstrap",
        "release_urls": [DESKTOP_RELEASE], **changes,
    }


class FinalSummaryTest(unittest.TestCase):
    def test_csv_and_markdown_keep_confidence_and_batch_links(self):
        rows = [
            measurement(category="no_clear_difference", platform="Jetson", effect=0,
                        ci_low=-1, ci_high=1, release_urls=[JETSON_RELEASE]),
            measurement(),
            measurement(category="engine", release_urls=[DESKTOP_RELEASE, JETSON_RELEASE]),
        ]
        result = list(csv.DictReader(io.StringIO(final_summary.render_csv(rows))))
        self.assertEqual([row["category"] for row in result],
                         ["rust", "engine", "no_clear_difference"])
        self.assertEqual(result[0]["ci_low"], "-12")
        self.assertEqual(result[1]["release_urls"], f"{DESKTOP_RELEASE} {JETSON_RELEASE}")
        md = final_summary.render_markdown(rows)
        self.assertLess(md.index("## Rust 本身"), md.index("## 非 Rust"))
        self.assertLess(md.index("## 非 Rust"), md.index("## 無明顯差異"))
        self.assertIn(r"p50 \| latency", md)
        self.assertIn("[-12, -8]", md)
        self.assertIn(f"]({JETSON_RELEASE})", md)

    def test_requires_ci_or_explicit_reason(self):
        with self.assertRaisesRegex(ValueError, "CI"):
            final_summary.render_csv([measurement(ci_low=None, ci_high=None, ci_method=None)])
        row = measurement(ci_low=None, ci_high=None, ci_method=None,
                          ci_note="單次映像盤點")
        self.assertIn("單次映像盤點", final_summary.render_markdown([row]))
        with self.assertRaisesRegex(ValueError, "CI"):
            final_summary.render_markdown([measurement(ci_low=-8, ci_high=-12)])

    def test_rejects_non_release_and_nonfinite_values(self):
        with self.assertRaisesRegex(ValueError, "release"):
            final_summary.render_csv([measurement(release_urls=["https://github.com/a/b/pull/1"])])
        with self.assertRaisesRegex(ValueError, "finite"):
            final_summary.render_markdown([measurement(effect=float("nan"))])
