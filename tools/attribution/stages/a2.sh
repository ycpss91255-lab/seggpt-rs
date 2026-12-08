#!/usr/bin/env bash
set -euo pipefail
workspace=$(bash tools/deploy_quant/workspace.sh)
exec nice -n 10 python3 -m tools.attribution.round2_ablation \
    --data "$workspace/data" --models "$workspace/output/onnx" \
    --output "$PWD/.cache/i31-round2/results/ablation"
