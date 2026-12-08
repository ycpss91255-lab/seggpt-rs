#!/usr/bin/env bash
set -euo pipefail
workspace=$(bash tools/deploy_quant/workspace.sh)
worker="$PWD/.cache/i31-final-supplement/timed-bin"
(cd "$worker" && sha256sum -c sha256.txt)
exec nice -n 10 python3 -m tools.attribution.round2_m7 \
    --data "$workspace/data" --models "$workspace/output/onnx" \
    --output "$PWD/.cache/i31-round2/results/m7" --rust-binary "$worker/seggpt_rs"
