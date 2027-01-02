#!/usr/bin/env bash
# A6：兩端實際生效的 ORT 設定、原生函式庫雜湊與 engine 快取命中證據。
set -euo pipefail
. "$(dirname "$0")/env.sh"
exec nice -n 10 python3 -m tools.attribution.round2_a6 \
    --data "$data" --models "$models" --contexts "$contexts" \
    --output "$results/a6" --rust-binary "$rust"
