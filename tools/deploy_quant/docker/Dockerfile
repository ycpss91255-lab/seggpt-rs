ARG SPIKE_IMAGE=seggpt-rust-spike:local
ARG RUST_IMAGE=ubuntu:24.04
FROM ${SPIKE_IMAGE} AS native
RUN set -eu; site=/opt/ort/lib/python3.11/site-packages; \
    mkdir -p /runtime/ort /runtime/cuda; \
    cp -a "$site"/onnxruntime/capi/libonnxruntime*.so* /runtime/ort/; \
    for lib in "$site"/nvidia/*/lib; do cp -a "$lib"/lib*.so* /runtime/cuda/; done

FROM ${RUST_IMAGE} AS rust-runtime
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 libstdc++6 && \
    rm -rf /var/lib/apt/lists/*
COPY --from=native /runtime/ort /opt/ort
COPY --from=native /runtime/cuda /opt/cuda
# ORT 1.31.1 連結 TRT 10。只攜帶 Linux sm_120 建置所需的資源。
COPY --from=trt10 /tensorrt_libs/libnvinfer.so.10 \
    /tensorrt_libs/libnvinfer_plugin.so.10 /tensorrt_libs/libnvonnxparser.so.10 \
    /tensorrt_libs/libnvinfer_builder_resource_ptx.so.10.16.1 \
    /tensorrt_libs/libnvinfer_builder_resource_sm120.so.10.16.1 /opt/trt/
COPY --from=binaries /deploy_quant /usr/local/bin/deploy_quant
ENV LD_LIBRARY_PATH=/usr/lib/wsl/lib:/opt/ort:/opt/cuda:/opt/trt \
    ORT_DYLIB_PATH=/opt/ort/libonnxruntime.so.1.31.1
ENTRYPOINT ["/usr/local/bin/deploy_quant"]
