#!/usr/bin/env bash
# M4：CPU EP，兩端 intra 執行緒一致。
set -euo pipefail
. "$(dirname "$0")/env.sh"
exec nice -n 10 python3 -m tools.attribution.round2_m4 \
    --data "$data" --models "$models" --output "$results/m4" --rust-binary "$rust"
