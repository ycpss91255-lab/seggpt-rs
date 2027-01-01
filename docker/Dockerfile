ARG RUST_IMAGE=rust:1.92.0-bookworm
ARG RUNTIME_IMAGE=ubuntu:24.04
ARG TEST_TOOLS_IMAGE=ghcr.io/ycpss91255-lab/test-tools:v0.43.0-rc9

# hadolint ignore=DL3006
FROM ${RUST_IMAGE} AS sys
ARG RUST_IMAGE
ARG BASE_IMAGE_DIGEST=""
ARG USER_NAME=user
ARG USER_GROUP=user
ARG USER_UID=1000
ARG USER_GID=1000
ARG DEBIAN_FRONTEND=noninteractive
COPY --chmod=0755 .base/dist/script/docker/build/apt-retry.sh /usr/local/libexec/base/apt-retry.sh
COPY .base/dist/script/docker/build/80-base-retries /etc/apt/apt.conf.d/80-base-retries
COPY script/image-init.sh /usr/local/libexec/seggpt/image-init.sh
RUN /usr/local/libexec/base/apt-retry.sh 4 15 -- apt-get install -y --no-install-recommends locales tzdata \
    && rm -rf /var/lib/apt/lists/* \
    && sed -i 's/^# *en_US.UTF-8/en_US.UTF-8/' /etc/locale.gen \
    && locale-gen \
    && bash /usr/local/libexec/seggpt/image-init.sh "$RUST_IMAGE" "$BASE_IMAGE_DIGEST" "$USER_NAME" "$USER_GROUP" "$USER_UID" "$USER_GID"
ENV LANG=en_US.UTF-8 LC_ALL=en_US.UTF-8 TZ=Asia/Taipei
LABEL org.opencontainers.image.base.name="${RUST_IMAGE}" \
      org.opencontainers.image.base.digest="${BASE_IMAGE_DIGEST}"

FROM sys AS devel-base
ARG CARGO_BUILD_JOBS=4
WORKDIR /opt/seggpt-src
# rust_src is a named build context supplied by Compose and build-worker.
# hadolint ignore=DL3022
COPY --from=rust_src seggpt_rs/ ./
RUN cargo build --locked --release --bins

FROM devel-base AS devel
ARG USER_NAME=user
COPY --chmod=0755 script/entrypoint.sh /entrypoint.sh
COPY --chmod=0755 .base/dist/script/docker/runtime/ /usr/local/lib/base/
RUN install -m 0755 target/release/seggpt-http /usr/local/bin/seggpt-http
ENV HOME="/home/${USER_NAME}" USER="${USER_NAME}"
WORKDIR /home/${USER_NAME}/work
USER ${USER_NAME}
ENTRYPOINT ["/usr/local/lib/base/entrypoint.sh"]
CMD ["bash"]

# hadolint ignore=DL3006
FROM ${TEST_TOOLS_IMAGE} AS test-tools-stage

FROM python:3.11-slim-bookworm AS ort-cpu
RUN --mount=from=rust_src,target=/rust bash /rust/install-native-runtime.sh cpu

FROM devel AS devel-test
ARG USER_NAME=user
ARG CARGO_BUILD_JOBS=4
# hadolint ignore=DL3066
USER root
COPY --from=ort-cpu /native/ort/ /native/ort/
COPY --from=test-tools-stage /usr/local/bin/shellcheck /usr/local/bin/hadolint /usr/local/bin/
COPY --from=test-tools-stage /opt/bats /opt/bats
COPY --from=test-tools-stage /usr/lib/bats /usr/lib/bats
COPY .hadolint.yaml /lint/.hadolint.yaml
COPY Dockerfile /lint/Dockerfile
COPY .base/dist/script/docker/wrapper/*.sh /lint/
COPY .base/dist/script/docker/lib /lint/lib
COPY script/image-init.sh /lint/image-init.sh
COPY .base/dist/test/bats/smoke/shared/ /smoke_test/
COPY .base/dist/test/bats/smoke/devel-test/ /smoke_test/
COPY test/bats/smoke/devel-test/ /smoke_test/
ENV BATS_LIB_PATH=/usr/lib/bats
RUN shellcheck -S warning /lint/*.sh /lint/lib/*.sh \
    && hadolint --config /lint/.hadolint.yaml /lint/Dockerfile \
    && ORT_DYLIB_PATH=/native/ort/libonnxruntime.so.1.31.1 cargo test --manifest-path /opt/seggpt-src/Cargo.toml --locked
USER ${USER_NAME}
RUN /opt/bats/bin/bats /smoke_test/

FROM python:3.11-slim-bookworm AS native
ARG TRT_BUILDER_RESOURCES=linux
# This is the same named context used by the Rust build stage.
# hadolint ignore=DL3022
COPY --from=rust_src install-native-runtime.sh copy-trt-runtime.sh /usr/local/bin/
RUN bash /usr/local/bin/install-native-runtime.sh "$TRT_BUILDER_RESOURCES"

# hadolint ignore=DL3006
FROM ${RUNTIME_IMAGE} AS runtime-base
ARG RUNTIME_IMAGE
ARG RUNTIME_IMAGE_DIGEST=""
ARG USER_NAME=user
ARG USER_GROUP=user
ARG USER_UID=1000
ARG USER_GID=1000
COPY --chmod=0755 .base/dist/script/docker/build/apt-retry.sh /usr/local/libexec/base/apt-retry.sh
COPY .base/dist/script/docker/build/80-base-retries /etc/apt/apt.conf.d/80-base-retries
COPY script/image-init.sh /usr/local/libexec/seggpt/image-init.sh
RUN /usr/local/libexec/base/apt-retry.sh 4 15 -- apt-get install -y --no-install-recommends libgomp1 libstdc++6 \
    && rm -rf /var/lib/apt/lists/* \
    && bash /usr/local/libexec/seggpt/image-init.sh "$RUNTIME_IMAGE" "$RUNTIME_IMAGE_DIGEST" "$USER_NAME" "$USER_GROUP" "$USER_UID" "$USER_GID" \
    && mkdir -p /models
LABEL org.opencontainers.image.base.name="${RUNTIME_IMAGE}" \
      org.opencontainers.image.base.digest="${RUNTIME_IMAGE_DIGEST}"
COPY --from=native /native/ /opt/seggpt/
COPY --from=devel-base /opt/seggpt-src/target/release/seggpt-http /usr/local/bin/
COPY --chmod=0755 .base/dist/script/docker/runtime/ /usr/local/lib/base/
COPY --chmod=0755 script/entrypoint.sh /entrypoint.sh
ENV ORT_DYLIB_PATH=/opt/seggpt/ort/libonnxruntime.so.1.31.1 \
    LD_LIBRARY_PATH=/usr/lib/wsl/lib:/opt/seggpt/ort:/opt/seggpt/cuda:/opt/seggpt/trt \
    HOME="/home/${USER_NAME}" USER="${USER_NAME}"
USER ${USER_NAME}

FROM runtime-base AS runtime
EXPOSE 8888
ENTRYPOINT ["/usr/local/lib/base/entrypoint.sh"]
CMD ["seggpt-http", "/models"]

FROM runtime AS runtime-test
COPY --from=test-tools-stage /opt/bats /opt/bats
COPY --from=test-tools-stage /usr/lib/bats /usr/lib/bats
COPY .base/dist/test/bats/smoke/shared/ /smoke_test/
COPY test/bats/smoke/runtime-test/ /smoke_test/
ENV BATS_LIB_PATH=/usr/lib/bats
RUN /opt/bats/bin/bats /smoke_test/
