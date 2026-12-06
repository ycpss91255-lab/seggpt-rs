import os
import tempfile
import unittest
from pathlib import Path

import numpy as np
import torch

import export_onnx
import torch_model
import torch_ref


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

    @unittest.skipUnless(os.environ.get("SEGGPT_WORKSPACE") == "/", "需使用匯出映像")
    def test_container_paths(self):
        self.assertEqual(export_onnx.OUTPUT, Path("/output"), "ONNX 應寫到容器的輸出掛載點")
        self.assertEqual(torch_ref.OUTPUT, Path("/output"), "golden 應寫到容器的輸出掛載點")
        self.assertEqual(torch_ref.DATA, Path("/testset"), "golden 應從唯讀測試集載入案例")
        self.assertEqual(torch_model.CHECKPOINT, Path("/checkpoint/seggpt_vit_large.pth"))

    def test_fp32_reference_on_cpu(self):
        self.assertTrue(hasattr(torch_ref, "predict"), "golden 須能直接用匯出模型在 CPU 計算")
        torch.manual_seed(0)
        model = torch_model.SegGPT(img_size=(64, 32), embed_dim=16, num_heads=2).eval()
        image = np.zeros((13, 15, 3), dtype=np.uint8)
        mask = np.ones(image.shape[:2], dtype=np.uint8)
        raw = torch_ref.predict(model, image, [image], [mask], torch.device("cpu"))
        self.assertEqual(raw.shape, (1, 3, 32, 32))
        self.assertEqual(raw.dtype, np.float32)
        self.assertTrue(np.isfinite(raw).all())
