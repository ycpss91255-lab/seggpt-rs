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
