"""直接載入匯出與 FP32 golden 使用的模型權重。"""

import os
from pathlib import Path

import torch
import yaml

from common import CHECKOUT, ROOT
from model import SegGPT

CHECKPOINT = Path(os.environ.get("SEGGPT_CHECKPOINT", ROOT / "model/seggpt_vit_large.pth"))
CONFIG = Path(os.environ.get("SEGGPT_MODEL_CONFIG", CHECKOUT / "model/seggpt_vit_large.yaml"))


def load_model(checkpoint=CHECKPOINT, config=CONFIG):
    settings = yaml.safe_load(config.read_text())
    if settings.pop("residual_block_indexes", ()) or settings.pop("use_act_checkpoint", False):
        raise ValueError("匯出工具只支援 SegGPT ViT-Large 的推論架構")
    weights = torch.load(checkpoint, map_location="cpu", weights_only=True)
    model = SegGPT(**settings)
    model.load_state_dict(weights["model"])
    return model.eval()
