import unittest

from measure_run import system_memory_mib


class MeasurementTests(unittest.TestCase):
    def test_uses_memavailable_instead_of_memfree(self):
        contents = "MemTotal: 65536 kB\nMemFree: 4096 kB\nMemAvailable: 32768 kB\n"
        self.assertEqual(system_memory_mib(contents), (64, 32))


if __name__ == "__main__":
    unittest.main()
