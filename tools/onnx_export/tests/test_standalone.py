import tempfile
import unittest
from pathlib import Path

import torch

import torch_model


class StandaloneExportTests(unittest.TestCase):
    def test_load_checkpoint_without_service(self):
        self.assertTrue(hasattr(torch_model, "load_model"), "匯出工具須能直接載入 checkpoint")
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            config = root / "model.yaml"
            config.write_text("img_size: [64, 32]\nembed_dim: 16\nnum_heads: 2\n")
            model = torch_model.SegGPT(img_size=(64, 32), embed_dim=16, num_heads=2)
            checkpoint = root / "model.pth"
            torch.save({"model": model.state_dict()}, checkpoint)
            loaded = torch_model.load_model(checkpoint, config)
            self.assertFalse(loaded.training)
            for name, value in model.state_dict().items():
                torch.testing.assert_close(loaded.state_dict()[name], value)
