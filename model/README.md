# SegGPT checkpoint and model config

Place the BAAI SegGPT ViT-Large checkpoint at `$SEGGPT_WORKSPACE/model/seggpt_vit_large.pth`. The checkpoint is about 1.4 GiB. The exporter uses the architecture settings in this checkout's `model/seggpt_vit_large.yaml`. [BAAI SegGPT weights](https://huggingface.co/BAAI/SegGPT)

Build the CPU exporter with `just onnx-export-image` and use it to generate the ONNX files for Rust. [ONNX export and FP32 golden](../doc/onnx-export.md)
