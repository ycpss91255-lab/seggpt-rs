#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

failures=0
check() {
    local name=$1 expected=$2 actual=$3
    if [[ $actual != *"$expected"* ]]; then
        printf '%s：預期包含 %s，實際為 %s\n' "$name" "$expected" "$actual" >&2
        failures=$((failures + 1))
    fi
}

check default-image 'AS http-runtime' "$(awk '/^FROM / { stage=$0 } END { print stage }' rust/Dockerfile)"
check default-image-command 'CMD ["/models"]' "$(tail -n 1 rust/Dockerfile)"
check default-build 'docker build -t seggpt-http:local rust' "$(just --dry-run 2>&1 || true)"
check default-run 'seggpt-http:local /models "$@"' "$(just --dry-run run 2>&1 || true)"
check run-gpu '--gpus all' "$(just --dry-run run 2>&1 || true)"
check default-test 'docker run --rm --network none seggpt-i40-test:local' "$(just --dry-run test 2>&1 || true)"
exit "$((failures != 0))"
