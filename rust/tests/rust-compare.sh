#!/usr/bin/env bash
set -euo pipefail

checkout=$(realpath "$(dirname "$0")/../..")
scratch=$(mktemp -d)
trap 'rm -r "$scratch"' EXIT

if ! TMPDIR="$scratch" PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$checkout/tools/rust_compare" \
    python3 -m unittest discover -s "$checkout/tools/rust_compare/tests"; then
    printf '比對測試應能在 CI 的暫存目錄執行成功\n' >&2
    exit 1
fi
