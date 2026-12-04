#!/usr/bin/env bash
set -euo pipefail

dockerfile="$(dirname "$0")/../jetson/Dockerfile"
check() {
    if ! grep -Eq "$1" "$dockerfile"; then
        printf 'Jetson Dockerfile 缺少%s\n' "$2" >&2
        exit 1
    fi
}

check '^ARG ORT_WHEEL_SHA256=[[:xdigit:]]{64}$' '完整的 ORT wheel SHA-256'
check 'pip install.*ORT_WHEEL\}#sha256=\$\{ORT_WHEEL_SHA256\}' 'wheel SHA-256 驗證'
check '^ARG RUSTUP_VERSION=[0-9]+\.[0-9]+\.[0-9]+$' '固定的 Rustup installer 版本'
check '^ARG RUSTUP_INIT_SHA256=[[:xdigit:]]{64}$' '完整的 Rustup installer SHA-256'
check "curl --proto '=https' --tlsv1.2" '下載的 HTTPS 與最低 TLS 版本限制'
check '/rustup/archive/\$\{RUSTUP_VERSION\}/aarch64-unknown-linux-gnu/rustup-init' '固定版本的 aarch64 installer 來源'
check 'RUSTUP_INIT_SHA256.*sha256sum -c' '執行 installer 前的 SHA-256 驗證'
