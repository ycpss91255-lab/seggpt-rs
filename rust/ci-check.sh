#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/seggpt_rs"
cargo fmt --check
cargo clippy --locked --all-targets -- -D warnings
# 預設測試目標包含 seggpt-http 的無 GPU 路由與請求契約測試。
cargo test --locked
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s ../jetson
bash ../jetson/test_ack.sh
bash ../jetson/test_prebuilt.sh
bash ../tests/ort-api.sh
bash ../tests/jetson-downloads.sh
