#!/usr/bin/env bash
# 在 Jetson 容器建置 jetson feature 的 Rust CLI（含 --sweep、分段計時與 --i35-worker）。
# 輸出到 target-round2，不影響 baseline 使用的 binary。
# 建置吃 CPU，與其他組共用機器，因此持共用量測鎖進行。
set -euo pipefail
ws=${SEGGPT_JETSON_WORKSPACE:-$HOME/seggpt_rust_ws}
repo=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
exec 8>"$ws/cache/measure.lock"
flock 8
printf 'issue=#46 start=%s expected_end=%s task=rust build\n' \
    "$(date -Iseconds)" "$(date -Iseconds -d '+15 min')" > "$ws/cache/measure.owner"
trap ': > "$ws/cache/measure.owner"' EXIT
docker run --rm --label seggpt.local=i46 --network host --cpus 6 \
    -v "$ws:/ws" -v "$repo:/src:ro" -w /src/rust/seggpt_rs \
    -e CARGO_HOME=/ws/cache/cargo -e CARGO_TARGET_DIR=/ws/cache/target-round2 \
    "${SEGGPT_JETSON_IMAGE:-seggpt-jetson7:i46}" \
    sh -c 'SEGGPT_RUSTC_VERSION="$(rustc -V)" nice -n 10 cargo build --locked --release \
        --no-default-features --features jetson --bin seggpt_rs --bin seggpt-http'
# rustc 版本同時寫入 worker 的 ready 事件與此記錄（#46 審查 M5）。
git -C "$repo" rev-parse HEAD > "$ws/cache/target-round2/release/seggpt_rs.source"
sha256sum "$ws/cache/target-round2/release/seggpt_rs" "$ws/cache/target-round2/release/seggpt-http" \
    >> "$ws/cache/target-round2/release/seggpt_rs.source"
