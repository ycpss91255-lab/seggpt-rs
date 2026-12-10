#!/usr/bin/env bash
set -euo pipefail

output=${1:?請指定盤點輸出目錄}
python_image=${2:-seggpt-remote-i31:python}
rust_image=${3:-seggpt-remote-i31:rust}
mkdir -p "$output"

for implementation in python rust; do
    case "$implementation" in
        python) image=$python_image ;;
        rust) image=$rust_image ;;
    esac
    docker image inspect "$image" > "$output/$implementation-image.json"
    docker image history --no-trunc --format '{{json .}}' "$image" \
        > "$output/$implementation-layers.jsonl"
done
