#!/usr/bin/env bash
set -euo pipefail
workspace=$(bash tools/deploy_quant/workspace.sh)
out="$workspace/output/i44"
mkdir -p "$out"
image=seggpt-i44-rust:local
docker image inspect "$image" > "$out/rust-image.json"
docker history --no-trunc --format '{{json .}}' "$image" > "$out/rust-layers.jsonl"
docker run --rm --entrypoint /bin/sh seggpt-i44-rust:local -c '
    find /opt \( -type f -o -type l \) | sort
    ldd /usr/local/bin/deploy_quant
' > "$out/rust-native-libraries.txt"
PYTHONDONTWRITEBYTECODE=1 python3 tools/deploy_quant/summarize.py "$out"
