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
assert_contains "$worker" 'image_name: seggpt'
assert_contains "$worker" "merge_group_same_repo: 'true'"
assert_contains "$worker" 'context_path: docker'
assert_contains "$worker" 'platforms: linux/amd64'
assert_contains "$worker" 'build_runtime: true'
assert_contains "$worker" 'rust_src=./rust'
assert_contains "$worker" 'CARGO_BUILD_JOBS=4'
if [[ -n "$(job rust-runtime-image)" ]]; then
    printf '%s\n' '斷言失敗：base build-worker 必須是 CI 唯一的 HTTP 打包工作' >&2
    exit 1
fi
runtime=$(job rust-contracts)
exporter=$(job onnx-export)
for check in base_docker base_runtime base_ci; do
    command="bash test/$check.sh"
    assert_contains "$runtime" "$command"
    if [[ "$exporter" == *"$command"* ]]; then
        printf '斷言失敗：ONNX exporter job 不應執行 %s\n' "$command" >&2
        exit 1
    fi
done
for check in default-recipes cpu-accept rust-compare; do
    assert_contains "$runtime" "bash rust/tests/$check.sh"
done
if [[ "$runtime" == *'docker build'* ]]; then
    printf '%s\n' '斷言失敗：Rust 契約工作不得建置 Docker 映像' >&2
    exit 1
fi
assert_contains "$(job call-release)" 'needs: [call-docker-build, rust, rust-contracts, onnx-export]'
assert_contains "$(job ci-rollup)" 'needs: [call-docker-build, rust, rust-contracts, onnx-export]'
