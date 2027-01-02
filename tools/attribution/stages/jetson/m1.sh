#!/usr/bin/env bash
# M1：HTTP 吞吐與並行（固定到達率或固定併發，CUDA 與 TensorRT，N=1/2）。
set -euo pipefail
. "$(dirname "$0")/env.sh"
exec nice -n 10 python3 -m tools.attribution.round2_m1 \
    --data "$data/testset" --models "$models" --contexts "$contexts" --output "$results/m1" "$@"
