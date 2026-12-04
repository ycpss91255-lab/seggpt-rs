FROM nvcr.io/nvidia/l4t-jetpack:r36.4.0@sha256:34ccf0f3b63c6da9eee45f2e79de9bf7fdf3beda9abfd72bbf285ae9d40bb673

ARG ORT_WHEEL=https://pypi.jetson-ai-lab.io/jp6/cu126/%2Bf/d98/0b934b9a29c1a/onnxruntime_gpu-1.24.0-cp310-cp310-linux_aarch64.whl
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3-pip curl ca-certificates build-essential pkg-config git \
 && rm -rf /var/lib/apt/lists/*
RUN python3 -m pip install --no-cache-dir "${ORT_WHEEL}" numpy==2.2.6 pillow==12.3.0

ENV RUSTUP_HOME=/opt/rustup CARGO_HOME=/opt/cargo PATH=/opt/cargo/bin:$PATH
RUN curl -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal --default-toolchain 1.92.0

ENV ORT_DYLIB_PATH=/usr/local/lib/python3.10/dist-packages/onnxruntime/capi/libonnxruntime.so.1.24.0
ENV LD_LIBRARY_PATH=/usr/local/lib/python3.10/dist-packages/onnxruntime/capi:/usr/local/cuda/lib64
WORKDIR /ws
