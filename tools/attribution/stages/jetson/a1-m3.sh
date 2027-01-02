#!/usr/bin/env bash
# A1/M3：CUDA FP32、TF32、TensorRT EPContext 分段計時（Jetson）。
set -euo pipefail
. "$(dirname "$0")/env.sh"
exec nice -n 10 python3 -m tools.attribution.round2_segments \
    --data "$data" --models "$models" --contexts "$contexts" \
    --output "$results/segments" --rust-binary "$rust" --run
