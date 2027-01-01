# Jetson JetPack 7（SBSA）共用量測映像：容器自帶 CUDA 13.2.1／cuDNN 9.22／TensorRT 10.16.1（首個支援 SBSA Orin iGPU 的 TRT 10），ORT 1.24.0 由兩端共用
FROM nvcr.io/nvidia/tensorrt:26.05-py3@sha256:c8b988f569903dd76f316d0ced022cf9668b788161264123f9d18657061d3e42

ARG ORT_WHEEL=onnxruntime_gpu-1.24.0-cp312-cp312-linux_aarch64.whl
ARG ORT_WHEEL_SHA256=012c10bef23a39f074730d158b72f797a7314f2695c65835a0669b57282422f6
COPY ${ORT_WHEEL} /tmp/
RUN printf '%s  %s\n' "${ORT_WHEEL_SHA256}" "/tmp/${ORT_WHEEL}" | sha256sum -c - \
 && python3 -m pip install --no-cache-dir "/tmp/${ORT_WHEEL}" numpy==2.2.6 pillow==12.3.0 onnx==1.17.0 opencv-python-headless==4.10.0.84 \
 && rm "/tmp/${ORT_WHEEL}"

ARG RUSTUP_VERSION=1.28.2
ARG RUSTUP_INIT_SHA256=e3853c5a252fca15252d07cb23a1bdd9377a8c6f3efa01531109281ae47f841c
ENV RUSTUP_HOME=/opt/rustup CARGO_HOME=/opt/cargo PATH=/opt/cargo/bin:$PATH
RUN curl --proto '=https' --tlsv1.2 -fsSL -o /tmp/rustup-init \
    "https://static.rust-lang.org/rustup/archive/${RUSTUP_VERSION}/aarch64-unknown-linux-gnu/rustup-init" \
 && printf '%s  %s\n' "${RUSTUP_INIT_SHA256}" /tmp/rustup-init | sha256sum -c - \
 && chmod +x /tmp/rustup-init \
 && /tmp/rustup-init -y --profile minimal --default-toolchain 1.92.0 \
 && rm /tmp/rustup-init

# Rust 的 ort 以 ORT_DYLIB_PATH 所在目錄尋找 provider 共享庫，因此直接指向 wheel 內的實際檔案
RUN test -f /usr/local/lib/python3.12/dist-packages/onnxruntime/capi/libonnxruntime.so.1.24.0
ENV ORT_DYLIB_PATH=/usr/local/lib/python3.12/dist-packages/onnxruntime/capi/libonnxruntime.so.1.24.0 \
    NVIDIA_TF32_OVERRIDE=0 PYTHONDONTWRITEBYTECODE=1
WORKDIR /ws
