import pytest
import torch


@pytest.mark.parametrize(("n", "merge"), [(1, -1), (2, 0)])
def test_wrapper_contract(n, merge):
    from export_onnx import Inference

    class Model(torch.nn.Module):
        def forward(self, images, masks, bool_masked_pos, seg_type, merge_between_batch):
            assert bool_masked_pos.dtype == torch.bool
            assert bool_masked_pos.shape == (1, 1568)
            assert not bool_masked_pos[:, :784].any()
            assert bool_masked_pos[:, 784:].all()
            torch.testing.assert_close(seg_type, torch.ones((n, 1), dtype=torch.uint8))
            assert merge_between_batch == merge
            return images + masks, None

        def unpatchify(self, pred):
            return pred

    images = torch.zeros(n, 3, 896, 448)
    masks = torch.ones_like(images)
    pred = Inference(Model(), n)(images, masks)
    torch.testing.assert_close(pred, torch.ones(1, 3, 448, 448))


@pytest.mark.parametrize(("n", "merge"), [(1, -1), (2, 0)])
def test_wrapper_matches_small_seggpt_on_cpu(n, merge):
    from export_onnx import Inference
    from torch_model import SegGPT

    torch.manual_seed(0)
    model = SegGPT(img_size=(64, 32), embed_dim=16, num_heads=2,
                   decoder_embed_dim=8, use_rel_pos=True).eval()
    images = torch.rand(n, 3, 64, 32)
    masks = torch.rand_like(images)
    masked = torch.tensor([[False] * 4 + [True] * 4])
    seg_type = torch.ones(n, 1, dtype=torch.uint8)
    with torch.no_grad():
        patches, _ = model(images, masks, masked, seg_type, merge)
        expected = model.unpatchify(patches)[:1, :, 32:]
        actual = Inference(model, n, side=32)(images, masks)
    torch.testing.assert_close(actual, expected)


def test_exported_ensemble_runs_in_ort(tmp_path):
    import importlib.util
    import subprocess
    import sys

    import numpy as np

    from export_onnx import Inference, export_graph
    from torch_model import SegGPT

    torch.manual_seed(1)
    model = SegGPT(img_size=(64, 32), embed_dim=16, num_heads=2,
                   decoder_embed_dim=8, use_rel_pos=True).eval()
    images = torch.rand(2, 3, 64, 32)
    masks = torch.rand_like(images)
    wrapper = Inference(model, 2, side=32)
    with torch.no_grad():
        expected = wrapper(images, masks).numpy()

    graph = tmp_path / "model.onnx"
    export_graph(wrapper, (images, masks), graph)
    np.savez(tmp_path / "inputs.npz", images=images.numpy(), masks=masks.numpy())
    ort_python = sys.executable if importlib.util.find_spec("onnxruntime") else "/opt/ort/bin/python"
    subprocess.run(
        [ort_python, "-c", """
import numpy as np
import onnxruntime as ort
import sys
from pathlib import Path
directory = Path(sys.argv[1])
session = ort.InferenceSession(directory / "model.onnx", providers=["CPUExecutionProvider"])
with np.load(directory / "inputs.npz") as inputs:
    pred, = session.run(["pred"], dict(inputs))
np.save(directory / "pred.npy", pred)
""", str(tmp_path)],
        check=True,
    )
    np.testing.assert_allclose(np.load(tmp_path / "pred.npy"), expected, atol=2e-6, rtol=1e-5)
