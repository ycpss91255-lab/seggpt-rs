#!/usr/bin/env bash
# M7：冷啟動統一解碼與 trim 順序，暖、冷檔案快取分開。
set -euo pipefail
. "$(dirname "$0")/env.sh"
exec nice -n 10 python3 -m tools.attribution.round2_m7 \
    --data "$data" --models "$models" --output "$results/m7" --rust-binary "$rust"
