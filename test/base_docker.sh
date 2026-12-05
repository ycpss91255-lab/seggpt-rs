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

assert 'docker/.base 必須包含 base 的 dist Dockerfile' test -f docker/.base/dist/dockerfile/Dockerfile
assert '根目錄的 .gitattributes 必須標記 docker/.base 為 vendored' \
    grep -Fxq 'docker/.base/** linguist-vendored' .gitattributes

if [[ -n ${BASE_REFERENCE:-} ]]; then
    assert 'docker/.base 必須與 main 的固定版 subtree 完全相同' \
        diff -qr --no-dereference "$BASE_REFERENCE" docker/.base
fi
