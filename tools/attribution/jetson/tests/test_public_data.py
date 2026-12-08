import unittest

from tools.attribution.jetson import public_data


class PublicDataTest(unittest.TestCase):
    def test_hides_hosts_addresses_accounts_and_paths_without_removing_error(self):
        ip4 = ".".join(("192", "0", "2", "5"))
        ip6 = ":".join(("2001", "db8", "", "1"))
        account = "@".join(("agent", "jetson.local"))
        private_path = "/".join(("", "home", "agent", "ws"))
        text = f'OOM on {account} {ip4} "[{ip6}]" {private_path} and /ws/models/n1.onnx'
        self.assertEqual(public_data.sanitize(text, ["jetson.local"]),
                         'OOM on <account> <address> "[<address>]" <path> and <path>')

    def test_preserves_versions_and_inference_diagnostics(self):
        text = "ORT 1.24.0 error: cudaErrorMemoryAllocation at n8. Bytes 1,234."
        self.assertEqual(public_data.sanitize(text, ["jetson.local"]), text)

    def test_preserves_tegrastats_fields_that_include_an_at_sign(self):
        text = "CPU [2%@2201,0%@2201] cpu@55.093C soc2@51.625C tj@55.093C VDD_IN 1200mW/1100mW"
        self.assertEqual(public_data.sanitize(text, ["jetson.local"]), text)
