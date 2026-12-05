# Rust 與 ONNX 工具鏈。
FROM python:3.11-slim-bookworm

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update \
 && apt-get install -y --no-install-recommends build-essential pkg-config curl ca-certificates \
 && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir numpy==1.26.4 opencv-python-headless==4.10.0.84 onnx==1.19.1 Pillow==13.0.0
RUN python -c "from PIL import Image"

# ORT 與 TensorRT 工具使用獨立的 venv。
RUN python -m venv /opt/ort \
 && /opt/ort/bin/pip install --no-cache-dir \
      "onnxruntime-gpu[cuda,cudnn]==1.31.1" "tensorrt-cu13-libs" numpy "opencv-python-headless==4.10.0.84"

# Rust 工具鏈。
ENV RUSTUP_HOME=/opt/rustup CARGO_HOME=/opt/cargo PATH=/opt/cargo/bin:$PATH
RUN curl -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal --default-toolchain 1.91.1 \
 && rustc --version
