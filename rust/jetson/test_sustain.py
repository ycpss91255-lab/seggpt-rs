import unittest
from pathlib import Path

from sustain import repeated_cases


class SustainTests(unittest.TestCase):
    def test_assigns_stable_unique_ids_and_absolute_assets(self):
        case = {"id": "original", "target": "a.png",
                "refs": [{"image": "b.png", "mask": "c.png"}]}
        rows = repeated_cases(case, Path("/ws/data/testset"), 2)
        self.assertEqual([row["id"] for row in rows], ["repeat-000000", "repeat-000001"])
        self.assertEqual(rows[0]["target"], "/ws/data/testset/a.png")
        self.assertEqual(rows[1]["refs"], [{
            "image": "/ws/data/testset/b.png", "mask": "/ws/data/testset/c.png",
        }])
        self.assertEqual(case["target"], "a.png")


if __name__ == "__main__":
    unittest.main()
