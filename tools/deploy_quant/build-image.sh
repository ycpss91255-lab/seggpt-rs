#!/usr/bin/env bash
set -euo pipefail
workspace=$(bash tools/deploy_quant/workspace.sh)
implementation=$1
binaries="$workspace/output/i44/binaries"
mkdir -p "$binaries"
trt="$binaries"
case "$implementation" in
    rust)
        test -x "$binaries/deploy_quant" || {
            echo '請先執行 just deploy-quant-build-rust' >&2
            exit 1
        }
        # 可重用 #36 已下載的同版本唯讀函式庫。
        trt="$workspace/.cache/trt10"
        if [[ ! -f "$trt/tensorrt_cu13_libs-10.16.1.11.dist-info/METADATA" ]]; then
            trt="$workspace/.cache/i44-trt10"
            if [[ ! -f "$trt/tensorrt_cu13_libs-10.16.1.11.dist-info/METADATA" ]]; then
                docker run --rm -v "$workspace:/ws" -e PIP_CACHE_DIR=/ws/.cache/i44-pip \
                    seggpt-rust-spike:local /opt/ort/bin/python -m pip install \
                    --only-binary=:all: --no-deps --target /ws/.cache/i44-trt10 \
                    tensorrt-cu13-libs==10.16.1.11
            fi
        fi
        ;;
    *) echo "未知的 runtime：$implementation" >&2; exit 2 ;;
esac
docker build --target "$implementation-runtime" \
    --build-context "binaries=$binaries" --build-context "trt10=$trt" \
    -t "seggpt-i44-$implementation:local" -f tools/deploy_quant/docker/Dockerfile .
