#!/usr/bin/env bash
set -euo pipefail
workspace=$(bash tools/deploy_quant/workspace.sh)
cache="$workspace/.cache/i44-trivy"
out="$workspace/output/i44"
mkdir -p "$cache" "$out"

docker build -f tools/deploy_quant/docker/Trivy.Dockerfile \
    -t seggpt-i44-trivy:local tools/deploy_quant/docker
scanner=(docker run --rm -v "$workspace:/ws" seggpt-i44-trivy:local
         --cache-dir /ws/.cache/i44-trivy)
"${scanner[@]}" image --download-db-only
if [[ $# == 0 ]]; then
    set -- rust
fi
for implementation in "$@"; do
    "${scanner[@]}" --version > "$out/trivy-$implementation-version.txt"
    date -u +%FT%TZ > "$out/trivy-$implementation-date.txt"
    image="seggpt-i44-$implementation:local"
    docker image inspect --format '{{.Id}}' "$image" > "$out/trivy-$implementation-image.txt"
    docker image save -o "$cache/$implementation.tar" "$image"
    "${scanner[@]}" image --skip-db-update --scanners vuln \
        --input "/ws/.cache/i44-trivy/$implementation.tar" --format json \
        --output "/ws/output/i44/trivy-$implementation.json"
done
