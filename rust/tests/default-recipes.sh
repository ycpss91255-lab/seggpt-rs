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

check default-build 'docker buildx build --load --target runtime' "$(just --dry-run 2>&1 || true)"
check build-context '--build-context rust_src=./rust' "$(just --dry-run build 2>&1 || true)"
check run-command 'seggpt-http --ep "$ep" /models "$@"' "$(just --dry-run run instance 2 2>&1 || true)"
check run-cpu 'ep=cpu' "$(just --dry-run run 2>&1 || true)"
check run-gpu 'gpu=(--gpus all)' "$(just --dry-run run 2>&1 || true)"
check test-devel 'devel-test' "$(just --dry-run test 2>&1 || true)"
check test-runtime 'runtime-test' "$(just --dry-run test 2>&1 || true)"
exit "$((failures != 0))"
