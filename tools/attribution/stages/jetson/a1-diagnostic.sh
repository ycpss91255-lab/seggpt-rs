#!/usr/bin/env bash
# A1：TensorRT EPContext 單獨診斷（ORT profile，矩陣外）。
set -euo pipefail
. "$(dirname "$0")/env.sh"
exec nice -n 10 python3 -m tools.attribution.round2_trt_diagnostic \
    --data "$data" --models "$models" --contexts "$contexts" \
    --output "$results/trt-diagnostic" --rust-binary "$rust"
