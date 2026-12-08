import unittest

from tools.attribution.jetson import public_data


class PublicDataTest(unittest.TestCase):
    def test_hides_hosts_addresses_accounts_and_paths_without_removing_error(self):
        text = 'OOM on agent@jetson.local 192.0.2.5 "[2001:db8::1]" /home/agent/ws and /ws/models/n1.onnx'
        self.assertEqual(public_data.sanitize(text, ["jetson.local"]),
                         'OOM on <account> <address> "[<address>]" <path> and <path>')

    def test_preserves_versions_and_inference_diagnostics(self):
        text = "ORT 1.24.0 error: cudaErrorMemoryAllocation at n8. Bytes 1,234."
        self.assertEqual(public_data.sanitize(text, ["jetson.local"]), text)
