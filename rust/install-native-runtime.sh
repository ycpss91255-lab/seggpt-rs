#!/usr/bin/env bash
set -euo pipefail

resources=${1:?請指定 TensorRT builder 資源}
python -m pip install --no-cache-dir \
    'onnxruntime-gpu[cuda,cudnn]==1.31.1' 'tensorrt-cu13-libs==10.16.1.11'
site=$(python -c 'import sysconfig; print(sysconfig.get_path("platlib"))')

mkdir -p /native/ort /native/cuda /native/trt
cp -a "$site"/onnxruntime/capi/libonnxruntime*.so* /native/ort/
for directory in "$site"/nvidia/*/lib; do
    cp -a "$directory"/lib*.so* /native/cuda/
done
bash "$(dirname "$0")/copy-trt-runtime.sh" "$site/tensorrt_libs" /native/trt "$resources"
