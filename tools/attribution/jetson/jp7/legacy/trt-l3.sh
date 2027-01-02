#!/usr/bin/env bash
# #46：TensorRT engine 改以 builder optimization level 3 重建（與 #35 N=1/2、#47、#48 一致），再重跑 baseline 的 TensorRT 格。
# level 0 的 engine、EPContext 與 baseline 原始資料改名保留。
set -uo pipefail
here=$(cd "$(dirname "$0")" && pwd)
ws=${SEGGPT_JETSON_WORKSPACE:?請指定獨立的歷史實驗工作區}
repo=${SEGGPT_LEGACY_REPO:?請指定當時版本的 repo}
img=${SEGGPT_JETSON_IMAGE:-seggpt-jetson7:i46}
out=$ws/output/i46-trt-l3
mkdir -p "$out"; log() { echo "$(date -Iseconds) $*" | tee -a "$out/trt-l3.log"; }
gpu() { docker run --rm --label seggpt.local=i46 -v "$ws:/ws" -v "$repo:/repo:ro" -w /repo --device nvidia.com/gpu=all \
  --network none -e SEGGPT_TESTSET=/ws/data/testset -e I35_N8_ARENA_BYTES=$((28 * 1024**3)) "$img" "$@"; }
lock() { exec 8>"$ws/cache/measure.lock"; flock 8
  printf 'issue=#46 start=%s expected_end=%s task=%s\n' "$(date -Iseconds)" "$(date -Iseconds -d "+$1 min")" "$2" > "$ws/cache/measure.owner"; }
unlock() { : > "$ws/cache/measure.owner"; flock -u 8; exec 8>&-; }
# 1. 保留 level 0
if [ ! -d "$ws/cache/engines-level0" ]; then
  mv "$ws/cache/engines" "$ws/cache/engines-level0"; mkdir -p "$ws/cache/models-level0"
  for n in 1 2 4 8; do mv "$ws/cache/models/context_n$n.onnx" "$ws/cache/models/engine_n$n.engine" "$ws/cache/models-level0/" 2>/dev/null; done
  mv "$ws/output/i46-baseline/raw" "$ws/output/i46-baseline/raw-level0"
  for f in summary.clean.json:summary-level0.json summary.json:summary-level0-raw.json baseline.log:baseline-level0.log runner.log:runner-level0.log; do
    mv "$ws/output/i46-baseline/${f%%:*}" "$ws/output/i46-baseline/${f##*:}"; done
fi
# 2. 持鎖建置 level 3 engine（workspace 依 N；失敗則加倍重試，各次 log 保留）
lock 60 "trt engine build level3 N=1/2/4/8"
for n in 1 2 4 8; do
  [ -f "$ws/cache/models/context_n$n.onnx" ] && continue
  case $n in 1|2) w=2;; 4) w=8;; 8) w=16;; esac
  while :; do
    rm -rf "$ws/cache/engines/n$n"; start=$(date +%s)
    gpu python3 -m tools.attribution.jetson.context "$n" "/ws/cache/engines/n$n" /ws/cache/models \
      --build "/ws/output/onnx/seggpt_n$n.onnx" --builder-level 3 --workspace-gib "$w" > "$out/engine-n$n-ws$w.log" 2>&1
    rc=$?; log "engine n=$n level=3 workspace_gib=$w exit=$rc seconds=$(( $(date +%s) - start ))"
    [ $rc = 0 ] && break
    [ $w -ge 32 ] && { log "engine n=$n level3 failed up to 32 GiB"; break; }
    w=$((w * 2))
  done
done
ls -la "$ws/cache/engines"/*/ > "$out/engines.txt" 2>&1
unlock
# 3. baseline 的 TensorRT 格（與原 baseline 相同協定：閘門、tegrastats、devfreq、主機快照）
sed -e 's|out=$ws/output/i46-baseline/raw|out=$ws/output/i46-baseline/raw|' \
    -e 's|for ep in cuda tensorrt; do|for ep in tensorrt; do|' -e "s|+40 min|+90 min|" "$here/baseline.sh" > "$out/baseline-trt.sh"
mkdir -p "$ws/output/i46-baseline/raw"
log "baseline tensorrt start"
bash "$out/baseline-trt.sh"
log TRT_L3_DONE
