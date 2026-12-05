"""直接載入匯出與 FP32 golden 使用的模型權重。"""

import os
import sys
from pathlib import Path
from types import ModuleType

import torch
import yaml

from common import CHECKOUT, ROOT
from model import SegGPT

CHECKPOINT = Path(os.environ.get("SEGGPT_CHECKPOINT", ROOT / "model/seggpt_vit_large.pth"))
CONFIG = Path(os.environ.get("SEGGPT_MODEL_CONFIG", CHECKOUT / "model/seggpt_vit_large.yaml"))

# 舊參考流程在切換 FP32 golden 前仍使用 SegGPTBackend。
os.environ["TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD"] = "1"
detectron2 = ModuleType("detectron2")
detectron2.layers = ModuleType("detectron2.layers")
detectron2.layers.CNNBlockBase = type("CNNBlockBase", (torch.nn.Module,), {})
sys.modules["detectron2"] = detectron2
sys.modules["detectron2.layers"] = detectron2.layers


def backend():
    from seggpt.api import SegGPTBackend

    return SegGPTBackend(CHECKPOINT, CONFIG)


def load_model(checkpoint=CHECKPOINT, config=CONFIG):
    settings = yaml.safe_load(config.read_text())
    if settings.pop("residual_block_indexes", ()) or settings.pop("use_act_checkpoint", False):
        raise ValueError("匯出工具只支援 SegGPT ViT-Large 的推論架構")
    weights = torch.load(checkpoint, map_location="cpu", weights_only=True)
    model = SegGPT(**settings)
    model.load_state_dict(weights["model"])
    return model.eval()
