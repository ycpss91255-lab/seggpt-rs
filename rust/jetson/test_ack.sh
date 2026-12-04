#!/usr/bin/env bash
set -euo pipefail

script="$(cd -- "$(dirname -- "$0")" && pwd)/matrix.sh"
eval "$(sed -n '/^wait_ack() {/,/^}/p' "$script")"
scratch=$(mktemp -d)
trap 'rm -r "$scratch"' EXIT
cd "$scratch"
mkdir -p cache/clocks
reference=sent-request
touch -t 202001010000 "$reference"
sleep() { return 0; }

printf 'before\n' > cache/clocks/ack-dropcaches
if wait_ack dropcaches "$reference" >/dev/null 2>&1; then
    echo '尚未記錄清 cache 後的容量時，不應接受 ack' >&2
    exit 1
fi
printf 'after\n' >> cache/clocks/ack-dropcaches
wait_ack dropcaches "$reference"
touch -t 201901010000 cache/clocks/ack-dropcaches
if wait_ack dropcaches "$reference" >/dev/null 2>&1; then
    echo '不應接受上一輪留下的 ack' >&2
    exit 1
fi
