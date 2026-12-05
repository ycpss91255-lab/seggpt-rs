#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

job() {
    awk -v name="$1" '
        $0 == "  " name ":" { selected = 1; next }
        selected && /^  [^ ]/ { exit }
        selected { print }
    ' .github/workflows/main.yaml
}

assert_contains() {
    local section=$1 expected=$2
    if [[ "$section" != *"$expected"* ]]; then
        printf '斷言失敗：CI 必須宣告 %s\n' "$expected" >&2
        exit 1
    fi
}

worker=$(job call-docker-build)
assert_contains "$worker" 'uses: ycpss91255-lab/base/.github/workflows/build-worker.yaml@v0.43.0-rc9'
assert_contains "$worker" 'context_path: docker'
assert_contains "$worker" 'platforms: linux/amd64'
assert_contains "$worker" 'build_runtime: true'
assert_contains "$worker" 'rust_src=./rust'
assert_contains "$worker" 'CARGO_BUILD_JOBS=4'
assert_contains "$(job ci-rollup)" 'needs: [call-docker-build, rust, rust-runtime-image, onnx-export]'
