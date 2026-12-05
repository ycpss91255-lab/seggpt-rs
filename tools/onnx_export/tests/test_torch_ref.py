import torch


def test_fp32_reference_disables_cudnn_tf32(monkeypatch):
    from torch_ref import configure_reference_precision

    monkeypatch.setattr(torch.backends.cudnn, "allow_tf32", True)
    configure_reference_precision("fp32")
    assert not torch.backends.cudnn.allow_tf32
    configure_reference_precision("tf32")
    assert torch.backends.cudnn.allow_tf32


def test_can_select_one_prompt_count_for_sweep(monkeypatch):
    import torch_ref

    small = {"id": "sweep-n1", "refs": [{}]}
    large = {"id": "sweep-n8", "refs": [{}] * 8}
    monkeypatch.setattr(torch_ref, "cases", lambda sweep: [small, large])
    assert torch_ref.reference_cases(sweep=True, n=8) == [large]
    assert torch_ref.reference_cases(sweep=True, n=None) == [small, large]
