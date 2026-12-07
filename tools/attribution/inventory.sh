#!/usr/bin/env bash
set -euo pipefail

output=${1:?請指定盤點輸出目錄}
mkdir -p "$output"

for implementation in python rust; do
    image="seggpt-remote-i31:$implementation"
    docker image inspect "$image" > "$output/$implementation-image.json"
    docker image history --no-trunc --format '{{json .}}' "$image" \
        > "$output/$implementation-layers.jsonl"
done
