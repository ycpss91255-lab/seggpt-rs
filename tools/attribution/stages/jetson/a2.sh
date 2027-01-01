#!/usr/bin/env bash
# A2：Python 前處理消融（需先完成 A1/M3 的 Rust FP32 分段）。
set -euo pipefail
. "$(dirname "$0")/env.sh"
exec nice -n 10 python3 -m tools.attribution.round2_ablation \
    --data "$data" --models "$models" --output "$results/ablation"
