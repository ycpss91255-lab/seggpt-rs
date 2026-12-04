#!/usr/bin/env bash
set -euo pipefail

manifest=$(dirname "$0")/../seggpt_rs/Cargo.toml
check_api() {
    local expected=$1
    shift
    local features
    if ! features=$(cargo tree --locked --offline --manifest-path "$manifest" -e features -i ort "$@" 2>&1); then
        printf "無法選用 ORT API %s：%s\n" "$expected" "$features" >&2
        return 1
    fi
    if [[ "$features" != *"ort feature \"api-$expected\""* ]]; then
        echo "預期啟用 ORT API $expected" >&2
        return 1
    fi
    if [[ "$expected" != 31 && "$features" == *'ort feature "api-31"'* ]]; then
        echo "Jetson 組態不可要求 ORT API 31" >&2
        return 1
    fi
}

check_api 31
check_api 24 --no-default-features --features jetson
