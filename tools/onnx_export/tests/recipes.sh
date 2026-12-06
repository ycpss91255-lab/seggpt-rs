#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../../.."

check() {
    local recipe=$1 expected=$2 actual
    shift 2
    actual=$(just --dry-run "$recipe" "$@" 2>&1) || true
    if [[ "$actual" != *"$expected"* ]]; then
        printf '%s: 預期命令包含 %s\n實際：%s\n' "$recipe" "$expected" "$actual" >&2
        return 1
    fi
}

failed=0
check onnx-export-image 'docker build -t seggpt-onnx-export:local tools/onnx_export' || failed=1
check onnx-export-image 'nice -n 10 docker build' || failed=1
check onnx-export 'nice -n 10 docker run --cpus=4' /ws/model /ws/output/rebuilt || failed=1
check onnx-export 'dst=/checkpoint,readonly' /ws/model /ws/output/rebuilt || failed=1
check onnx-export 'export_onnx.py --n 1' /ws/model /ws/output/rebuilt || failed=1
check onnx-export 'export_onnx.py --n 2' /ws/model /ws/output/rebuilt || failed=1
check torch-golden 'nice -n 10 docker run --cpus=4' /ws/model /ws/data/testset /ws/output/rebuilt || failed=1
check torch-golden 'dst=/testset,readonly' /ws/model /ws/data/testset /ws/output/rebuilt || failed=1
check torch-golden 'torch_ref.py' /ws/model /ws/data/testset /ws/output/rebuilt || failed=1
exit "$failed"
