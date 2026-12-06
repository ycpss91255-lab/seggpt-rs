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
cli_build='docker build --target runtime rust'
runtime=$(job rust-contracts)
exporter=$(job onnx-export)
assert_contains "$runtime" "run: $cli_build"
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
# 檢查整份 workflow 的命令，CLI 白名單限定工作與完整命令。
awk -v allowed="$cli_build" '
    /^  [[:alnum:]_-]+:$/ { job_name = substr($0, 3, length($0) - 3) }
    /^[[:space:]]*#/ { next }
    {
        line = $0
        sub(/^[[:space:]]+/, "", line)
        sub(/^(- )?run:[[:space:]]+/, "", line)
        command = command line
        if (sub(/\\[[:space:]]*$/, " ", command)) {
            next
        }
        if (command ~ /(^|[[:space:];|&])docker[[:space:]]+(buildx[[:space:]]+)?build[[:space:]]+([^;|&]*[[:space:]])?["\047]?(\.\/)?rust\/?["\047]?([[:space:];|&#]|$)/) {
            if (job_name == "rust-contracts" && command == allowed && !seen++) {
                command = ""
                next
            }
            printf "斷言失敗：CI 出現未列入白名單的 Rust 映像建置：%s\n", command > "/dev/stderr"
            exit 1
        }
        command = ""
    }
' .github/workflows/main.yaml
assert_contains "$(job call-release)" 'needs: [call-docker-build, rust, rust-contracts, onnx-export]'
assert_contains "$(job ci-rollup)" 'needs: [call-docker-build, rust, rust-contracts, onnx-export]'
