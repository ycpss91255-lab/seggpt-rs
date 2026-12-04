#!/usr/bin/env bash
set -euo pipefail

script="$(cd -- "$(dirname -- "$0")" && pwd)/matrix.sh"
eval "$(sed -n '/^prebuilt_cache() {/,/^}/p' "$script")"
scratch=$(mktemp -d)
trap 'rm -r "$scratch"' EXIT
mkdir -p "$scratch/engines"

printf 'before\n' > "$scratch/ack-dropcaches"
printf 'engine\n' > "$scratch/engines/sample.engine"
if prebuilt_cache "$scratch" >/dev/null 2>&1; then
    echo '清 cache 的 ack 不完整時，不應使用現有 engine' >&2
    exit 1
fi
printf 'after\n' >> "$scratch/ack-dropcaches"
[[ $(prebuilt_cache "$scratch") == "$scratch/engines" ]]
: > "$scratch/engines/sample.engine"
if prebuilt_cache "$scratch" >/dev/null 2>&1; then
    echo '空 engine 檔案不可重用' >&2
    exit 1
fi
