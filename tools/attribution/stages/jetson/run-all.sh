#!/usr/bin/env bash
# 依 #46 順序執行 Jetson round-2；各 stage 可續跑，已完成的格會略過。
# 每格由 desktop.py 的 Jetson profile 個別取得共用量測鎖並通過閘門。
set -euo pipefail
here=$(dirname "$0")
cd "$(git -C "$here" rev-parse --show-toplevel)"
for stage in a1-m3 a1-diagnostic a6 a2 m7 m6 m1 m4; do
    echo "$(date -Iseconds) stage $stage start"
    "$here/$stage.sh"
    echo "$(date -Iseconds) stage $stage done"
done
echo ROUND2_DONE
