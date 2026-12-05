FROM rust:1.92.0-bookworm AS build
WORKDIR /src
COPY seggpt_rs/ /src/
RUN cargo build --release --locked --bins

FROM build AS test
RUN cargo test --locked --no-run
CMD ["cargo", "test", "--locked", "--offline"]

FROM python:3.11-slim-bookworm AS smoke-tools
RUN pip install --no-cache-dir 'Pillow==12.2.0'
COPY runtime-smoke.py /usr/local/lib/runtime-smoke.py
ENTRYPOINT ["python", "/usr/local/lib/runtime-smoke.py"]

FROM python:3.11-slim-bookworm AS native
RUN pip install --no-cache-dir 'onnxruntime-gpu[cuda,cudnn]==1.31.1' 'tensorrt-cu13-libs==10.16.1.11'
ARG TRT_BUILDER_RESOURCES=linux
COPY copy-trt-runtime.sh /usr/local/bin/copy-trt-runtime.sh
RUN set -eu; site=/usr/local/lib/python3.11/site-packages; \
    mkdir -p /native/ort /native/cuda /native/trt; \
    cp -a "$site"/onnxruntime/capi/libonnxruntime*.so* /native/ort/; \
    for dir in "$site"/nvidia/*/lib; do cp -a "$dir"/lib*.so* /native/cuda/; done; \
    bash /usr/local/bin/copy-trt-runtime.sh "$site/tensorrt_libs" /native/trt "$TRT_BUILDER_RESOURCES"

FROM ubuntu:24.04 AS runtime-base
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 libstdc++6 && \
    rm -rf /var/lib/apt/lists/*
COPY --from=native /native/ /opt/seggpt/
COPY --from=build /src/target/release/seggpt-infer /src/target/release/seggpt_rs /usr/local/bin/
ENV ORT_DYLIB_PATH=/opt/seggpt/ort/libonnxruntime.so.1.31.1 \
    LD_LIBRARY_PATH=/usr/lib/wsl/lib:/opt/seggpt/ort:/opt/seggpt/cuda:/opt/seggpt/trt
FROM runtime-base AS runtime
ENTRYPOINT ["seggpt-infer"]

FROM runtime-base AS http-runtime
COPY --from=build /src/target/release/seggpt-http /usr/local/bin/
EXPOSE 8888
ENTRYPOINT ["seggpt-http"]
CMD ["/models"]
