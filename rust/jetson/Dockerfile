FROM nvcr.io/nvidia/l4t-jetpack:r36.4.0@sha256:34ccf0f3b63c6da9eee45f2e79de9bf7fdf3beda9abfd72bbf285ae9d40bb673

ARG ORT_WHEEL=https://pypi.jetson-ai-lab.io/jp6/cu126/%2Bf/d98/0b934b9a29c1a/onnxruntime_gpu-1.24.0-cp310-cp310-linux_aarch64.whl
ARG ORT_WHEEL_SHA256=d980b934b9a29c1a9d6f39751edd7662b69fadd75556a10ff363773a58ce0950
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3-pip curl ca-certificates build-essential pkg-config git \
 && rm -rf /var/lib/apt/lists/*
RUN python3 -m pip install --no-cache-dir "${ORT_WHEEL}#sha256=${ORT_WHEEL_SHA256}" numpy==2.2.6 pillow==12.3.0

ARG RUSTUP_VERSION=1.28.2
ARG RUSTUP_INIT_SHA256=e3853c5a252fca15252d07cb23a1bdd9377a8c6f3efa01531109281ae47f841c
ENV RUSTUP_HOME=/opt/rustup CARGO_HOME=/opt/cargo PATH=/opt/cargo/bin:$PATH
RUN curl --proto '=https' --tlsv1.2 -fsSL -o /tmp/rustup-init \
    "https://static.rust-lang.org/rustup/archive/${RUSTUP_VERSION}/aarch64-unknown-linux-gnu/rustup-init" \
 && printf '%s  %s\n' "${RUSTUP_INIT_SHA256}" /tmp/rustup-init | sha256sum -c - \
 && chmod +x /tmp/rustup-init \
 && /tmp/rustup-init -y --profile minimal --default-toolchain 1.92.0 \
 && rm /tmp/rustup-init

ENV ORT_DYLIB_PATH=/usr/local/lib/python3.10/dist-packages/onnxruntime/capi/libonnxruntime.so.1.24.0
ENV LD_LIBRARY_PATH=/usr/local/lib/python3.10/dist-packages/onnxruntime/capi:/usr/local/cuda/lib64
WORKDIR /ws
