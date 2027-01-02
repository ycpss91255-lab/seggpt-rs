#!/usr/bin/env bash
# #46 JP7 冒煙（level 3 engine）：兩端 CUDA／TensorRT × N=1/2/4/8 的遮罩、ORT profile、build info，
# 以及程序實際映射的原生庫雜湊（含 cuDNN、cuBLAS、TensorRT plugin）與套件版本。持共用量測鎖。
set -uo pipefail
out=${1:?用法：smoke.sh OUTPUT}
ws=${SEGGPT_JETSON_WORKSPACE:-$HOME/seggpt_rust_ws}
repo=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
img=${SEGGPT_JETSON_IMAGE:-seggpt-jetson7:i46}
rust=/ws/cache/target-round2/release/seggpt_rs
mkdir -p "$out"
dk() { docker run --rm --label seggpt.local=i46 -v "$ws:/ws" -v "$repo:/repo:ro" -w /repo --device nvidia.com/gpu=all \
  --network none -e I46_BUILDER_LEVEL=3 -e SEGGPT_WORKSPACE=/ws -e SEGGPT_TESTSET=/ws/data/testset -e SEGGPT_N8_ARENA_BYTES=$((28 * 1024**3)) "$img" "$@"; }
exec 8>"$ws/cache/measure.lock" || exit 1; flock 8 || exit 1
printf 'issue=#46 start=%s expected_end=%s task=smoke level3\n' "$(date -Iseconds)" "$(date -Iseconds -d '+30 min')" > "$ws/cache/measure.owner"
trap ': > "$ws/cache/measure.owner"' EXIT
dk python3 -m tools.attribution.jetson.runner "/ws/${out#"$ws"/}/runs" /ws/cache/models "$rust" --smoke > "$out/runner.log" 2>&1
echo "runner exit=$?" >> "$out/runner.log"
dk bash -c 'python3 -m pip freeze; python3 -c "import cv2; print(cv2.getBuildInformation())"; rustc -V 2>/dev/null; cat /etc/nv_tegra_release 2>/dev/null' > "$out/versions.txt" 2>&1
dk timeout 600 python3 -m tools.attribution.jetson.jp7.maps_probe "$rust" "/ws/${out#"$ws"/}" \
  > "$out/maps-sha256.txt" 2> "$out/maps-probe.log"
echo "maps exit=$?" >> "$out/runner.log"
# 任一格失敗就不標記完成，讓佇列停下。
if ! grep -qx "maps exit=0" "$out/runner.log" || grep -qE " failed$" "$out/runner.log" || ! grep -q "runner exit=0" "$out/runner.log"; then
  echo SMOKE_FAILED >> "$out/runner.log"; exit 1
fi
echo SMOKE_DONE >> "$out/runner.log"
