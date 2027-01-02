#!/usr/bin/env bash
set -euo pipefail
workspace=$(bash tools/deploy_quant/workspace.sh)
exec nice -n 10 python3 -m tools.attribution.round2_m1 \
    --data "$workspace/data/testset" --models "$workspace/output/onnx" \
    --contexts "$PWD/.cache/i31-desktop-run/contexts" --output "$PWD/.cache/i31-round2/results/m1"
