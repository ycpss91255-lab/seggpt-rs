#!/usr/bin/env bash
# M6：600 s 持續 HTTP 負載（CUDA），含 GPU 溫度、頻率與延遲漂移。
set -euo pipefail
. "$(dirname "$0")/env.sh"
exec nice -n 10 python3 -m tools.attribution.round2_m6 \
    --data "$data/testset" --models "$models" --output "$results/m6"
