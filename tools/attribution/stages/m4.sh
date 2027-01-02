#!/usr/bin/env bash
set -euo pipefail
workspace=$(bash tools/deploy_quant/workspace.sh)
out="$PWD/.cache/i31-round2/m4-bin"
test "$(cat "$out/validation.exit")" = 0
test "$(git -C rust/seggpt_rs hash-object src/main.rs Cargo.lock)" = "$(cat "$out/source.txt")"
(cd "$out" && sha256sum -c sha256.txt)
exec nice -n 10 python3 -m tools.attribution.round2_m4 \
    --data "$workspace/data" --models "$workspace/output/onnx" \
    --output "$PWD/.cache/i31-round2/results/m4" --rust-binary "$out/seggpt_rs"
