#!/usr/bin/env bash
set -euo pipefail

resources=${1:?請指定 TensorRT builder 資源}
ort_version=1.31.1
if [[ "$resources" == cpu ]]; then
    python3 -m pip install --no-cache-dir --no-deps --target /opt/ort "onnxruntime==$ort_version"
    mkdir -p /native/ort
    cp /opt/ort/onnxruntime/capi/libonnxruntime.so."$ort_version" /native/ort/
    exit 0
fi

python -m pip install --no-cache-dir \
    "onnxruntime-gpu[cuda,cudnn]==$ort_version" 'tensorrt-cu13-libs==10.16.1.11'
site=$(python -c 'import sysconfig; print(sysconfig.get_path("platlib"))')

mkdir -p /native/ort /native/cuda /native/trt
cp -a "$site"/onnxruntime/capi/libonnxruntime*.so* /native/ort/
for directory in "$site"/nvidia/*/lib; do
    cp -a "$directory"/lib*.so* /native/cuda/
done
bash "$(dirname "$0")/copy-trt-runtime.sh" "$site/tensorrt_libs" /native/trt "$resources"
