#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

assert() {
    local message=$1
    shift
    if ! "$@"; then
        printf '斷言失敗：%s\n' "$message" >&2
        exit 1
    fi
}

assert 'base 的下游 Dockerfile 必須存在' test -f docker/Dockerfile
for stage in sys devel-base devel devel-test runtime-base runtime runtime-test; do
    assert "缺少 base 映像階段 $stage" grep -Eq "^FROM .* AS $stage$" docker/Dockerfile
done
assert 'runtime-test 必須驗證真正的 runtime' grep -Fxq 'FROM runtime AS runtime-test' docker/Dockerfile
assert 'runtime 預設啟動 Rust HTTP' grep -Fxq 'CMD ["seggpt-http", "/models"]' docker/Dockerfile
if grep -Eq '^FROM .* AS http-runtime$|seggpt-http' rust/Dockerfile; then
    printf '%s\n' '斷言失敗：rust/Dockerfile 不得打包 HTTP 映像' >&2
    exit 1
fi
for dockerfile in docker/Dockerfile rust/Dockerfile; do
    assert "$dockerfile 必須使用共用的原生打包流程" \
        grep -Fq 'install-native-runtime.sh' "$dockerfile"
done
assert 'base 的 Rust 工具鏈版本須與 Rust 映像一致' \
    cmp -s <(sed -n 's/^ARG RUST_IMAGE=//p' docker/Dockerfile) \
           <(sed -n 's/^ARG RUST_IMAGE=//p' rust/Dockerfile)

assert_shared_setting() {
    local setting=$1 pattern=$2 base_value rust_value
    base_value=$(sed -nE "$pattern" docker/Dockerfile)
    rust_value=$(sed -nE "$pattern" rust/Dockerfile)
    assert "$setting 必須在 base Dockerfile 宣告" test -n "$base_value"
    assert "$setting 在兩個 Dockerfile 必須一致" test "$base_value" = "$rust_value"
}

assert_shared_setting ORT_DYLIB_PATH 's/^(ENV |[[:space:]]+)ORT_DYLIB_PATH=([^[:space:]]+).*$/\2/p'
assert_shared_setting LD_LIBRARY_PATH 's/^(ENV |[[:space:]]+)LD_LIBRARY_PATH=([^[:space:]]+).*$/\2/p'
assert_shared_setting 'native stage FROM' '/^FROM .+ AS native$/p'

assert 'base 開發配置預設不分配 GPU' grep -Fxq 'gpu_mode = "off"' docker/setup.toml
if grep -Eiq '^[[:space:]]*privileged[[:space:]]*=|SYS_ADMIN|/dev:/dev|cap_add' docker/setup.toml; then
    printf '%s\n' '斷言失敗：base 開發配置不得宣告 privileged、額外 capabilities 或整個 /dev 掛載。' >&2
    exit 1
fi
assert 'base 就地 justfile 必須有有效的 base 連結' test -f docker/justfile
