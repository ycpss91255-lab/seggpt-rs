from pathlib import Path
import unittest


JP7 = Path(__file__).resolve().parents[1] / "jp7"


class Jp7Test(unittest.TestCase):
    def test_matrix_and_queue_default_to_six_pairs_before_overrides(self):
        matrix = (JP7 / "matrix.sh").read_text()
        queue = (JP7 / "queue.sh").read_text()
        self.assertIn('set -- --warm-pairs 6 "$@"', matrix)
        self.assertIn('set -- --cold-pairs 6 "$@"', matrix)
        self.assertIn('--ep "$ep" --n "$n" "$@"', matrix)
        self.assertIn('local args=(--mode warm --mode cold --warm-pairs 6 --cold-pairs 6 "$@")', queue)
        self.assertIn('"$here/matrix.sh" "$v2/$name" "${args[@]}"', queue)

    def test_resume_requires_matching_matrix_arguments(self):
        queue = (JP7 / "queue.sh").read_text()
        matrix = (JP7 / "matrix.sh").read_text()
        self.assertIn('log "MATRIX_DONE $*"', matrix)
        self.assertIn('[[ $last == *" MATRIX_DONE ${args[*]}" ]]', queue)

    def test_smoke_requires_done_without_failures(self):
        from tempfile import TemporaryDirectory

        self.assertIn('if ! python3 "$here/smoke_status.py" "$v2/smoke/runner.log"; then',
                      (JP7 / "queue.sh").read_text())
        from tools.attribution.jetson.jp7.smoke_status import complete

        with TemporaryDirectory() as directory:
            path = Path(directory) / "runner.log"
            self.assertFalse(complete(path))
            for content, expected in (
                ("runner exit=0\n", False),
                ("cuda-n1-smoke-1-python failed\nSMOKE_DONE\n", False),
                ("SMOKE_DONE\ntensorrt-n8-smoke-1-rust failed\n", False),
                ("runner exit=0\nSMOKE_DONE\n", True),
            ):
                path.write_text(content)
                self.assertEqual(complete(path), expected, content)
