import unittest

from snapshot import verify


class SnapshotTests(unittest.TestCase):
    def test_validates_power_clocks_and_fan(self):
        automatic = {
            "nvpmodel": "NV Power Mode: MAXN\n0\n",
            "jetson_clocks": False,
            "fan": {"pwmfan": {"profile": "cool", "speed": [47]}},
        }
        locked = {
            **automatic, "jetson_clocks": True,
            "fan": {"pwmfan": {"profile": "manual", "speed": [100]}},
        }
        self.assertTrue(verify(automatic, "A"))
        self.assertTrue(verify(locked, "B"))
        self.assertFalse(verify(locked, "A"))
        self.assertFalse(verify(automatic, "B"))
        self.assertFalse(verify({**locked, "nvpmodel": "NV Power Mode: 30W\n"}, "B"))
        self.assertFalse(verify({**automatic, "fan": {}}, "A"))


if __name__ == "__main__":
    unittest.main()
