# DGX Spark（GB10，sm_121）量測環境。Python 與 Rust 共用同一份 ORT、CUDA、cuDNN 與 TensorRT。
FROM nvcr.io/nvidia/tensorrt:25.10-py3@sha256:e05a24cac3a9e14097d5c8b97d0823750757b17019130ef021a1dfb3f822204a

ARG ORT_WHEEL=onnxruntime_gpu-1.24.0-cp312-cp312-linux_aarch64.whl
ARG ORT_WHEEL_SHA256=012c10bef23a39f074730d158b72f797a7314f2695c65835a0669b57282422f6
RUN python3 -m pip download --no-cache-dir --no-deps --dest /tmp/ort \
      --index-url https://pypi.jetson-ai-lab.io/sbsa/cu130/+simple/ onnxruntime-gpu==1.24.0 \
 && printf '%s  %s\n' "$ORT_WHEEL_SHA256" "/tmp/ort/$ORT_WHEEL" | sha256sum -c - \
 && python3 -m pip install --no-cache-dir "/tmp/ort/$ORT_WHEEL" \
      numpy==1.26.4 onnx==1.17.0 "opencv-python-headless==4.10.*" \
 && rm -r /tmp/ort \
 && ln -s "$(python3 -c 'import importlib.util as u; print(u.find_spec("onnxruntime").submodule_search_locations[0])')/capi" /opt/ort

ARG RUSTUP_VERSION=1.28.2
ARG RUSTUP_INIT_SHA256=e3853c5a252fca15252d07cb23a1bdd9377a8c6f3efa01531109281ae47f841c
ENV RUSTUP_HOME=/opt/rustup CARGO_HOME=/opt/cargo PATH=/opt/cargo/bin:$PATH
RUN curl --proto '=https' --tlsv1.2 -fsSL -o /tmp/rustup-init \
      "https://static.rust-lang.org/rustup/archive/${RUSTUP_VERSION}/aarch64-unknown-linux-gnu/rustup-init" \
 && printf '%s  %s\n' "$RUSTUP_INIT_SHA256" /tmp/rustup-init | sha256sum -c - \
 && chmod +x /tmp/rustup-init \
 && /tmp/rustup-init -y --profile minimal --default-toolchain 1.92.0 \
 && rm /tmp/rustup-init

# 不設定 NVIDIA_TF32_OVERRIDE，TF32 只由 CUDA EP 的 use_tf32 決定。
ENV ORT_DYLIB_PATH=/opt/ort/libonnxruntime.so.1.24.0 PYTHONDONTWRITEBYTECODE=1
RUN ! ldd /opt/ort/libonnxruntime_providers_cuda.so /opt/ort/libonnxruntime_providers_tensorrt.so \
      | grep 'not found' | grep -v libonnxruntime_providers_shared
ENTRYPOINT []
WORKDIR /ws
