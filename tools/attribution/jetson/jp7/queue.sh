#!/usr/bin/env bash
# #46 第二批（依 #46、#35、PR #32 獨立審查補做）。在 Jetson 以 setsid 執行；每步可續跑，完成的格與建置會略過。
# 每個比較只改一個變因：main 為基準，其餘各組只改 SEGGPT_CONTROL_ENV 或 --cpuset 其中一項。
set -uo pipefail
here=$(cd "$(dirname "$0")" && pwd)
repo=$(git -C "$here" rev-parse --show-toplevel)
ws=${SEGGPT_JETSON_WORKSPACE:-$HOME/seggpt_rust_ws}
img=${SEGGPT_JETSON_IMAGE:-seggpt-jetson7:i46}
v2=$ws/output/i46-v2
mkdir -p "$v2"
log() { echo "$(date -Iseconds) $*" | tee -a "$v2/queue.log"; }
locked() {  # locked MINUTES TASK COMMAND...
  local minutes=$1 task=$2; shift 2
  ( exec 8>"$ws/cache/measure.lock"; flock 8
    printf 'issue=#46 start=%s expected_end=%s task=%s\n' "$(date -Iseconds)" "$(date -Iseconds -d "+$minutes min")" "$task" > "$ws/cache/measure.owner"
    "$@"; rc=$?; : > "$ws/cache/measure.owner"; exit $rc )
}
all="cuda:1 cuda:2 cuda:4 cuda:8 tensorrt:1 tensorrt:2 tensorrt:4 tensorrt:8"
ends="cuda:1 cuda:8 tensorrt:1 tensorrt:8"

[ -f "$v2/build.done" ] || { "$repo/tools/attribution/stages/jetson/build.sh" > "$v2/build.log" 2>&1 && touch "$v2/build.done"; }
log "build exit=$([ -f "$v2/build.done" ] && echo 0 || echo 1)"
[ -f "$v2/build.done" ] || exit 1
if ! python3 "$here/smoke_status.py" "$v2/smoke/runner.log"; then
  rm -rf "$v2/smoke"
  "$here/smoke.sh" "$v2/smoke" || { log "smoke failed"; exit 1; }
fi
log "smoke done"

# TensorRT N=8：同一 level 3，只改 workspace 上限（2／8／16 GiB、不設上限）；保留完整 verbose log。
for w in 2 8 16 0; do
  d=$v2/trt-n8-workspace/ws$w; [ -f "$d/exit" ] && continue; mkdir -p "$d"
  locked 30 "trt n8 workspace $w" bash -c "
    start=\$(date +%s)
    docker run --rm --label seggpt.local=i46 -v '$ws:/ws' -v '$repo:/repo:ro' -w /repo --device nvidia.com/gpu=all --network none '$img' \
      python3 -m tools.attribution.jetson.context 8 /ws/${d#"$ws"/}/engine /ws/${d#"$ws"/}/wrapped \
      --build /ws/output/onnx/seggpt_n8.onnx --builder-level 3 --workspace-gib $w > '$d/build.log' 2>&1
    echo \$? > '$d/exit'; echo \$(( \$(date +%s) - start )) > '$d/seconds'
    rm -f '$d'/engine/*.engine"
  log "trt n8 workspace=$w exit=$(cat "$d/exit") seconds=$(cat "$d/seconds")"
done

# 611 對 803–828 ms：trtexec 以 level 3、2 GiB 建 N=1 並逐層 profile，同時記 EMC 與 GPU 頻率。
d=$v2/trtexec-n1
if [ ! -f "$d/exit" ]; then
  mkdir -p "$d"
  locked 30 "trtexec n1 profile" bash -c "
    ( while :; do printf '%s\t%s\t%s\n' \"\$(date +%s.%N)\" \"\$(cat /sys/class/devfreq/17000000.gpu/cur_freq)\" \"\$(cat /sys/class/devfreq/bwmgr/cur_freq)\"; sleep 0.5; done ) > '$d/clocks.tsv' & cp=\$!
    docker run --rm --label seggpt.local=i46 -v '$ws:/ws' --device nvidia.com/gpu=all --network none '$img' \
      /usr/src/tensorrt/bin/trtexec --onnx=/ws/output/onnx/seggpt_n1.onnx --builderOptimizationLevel=3 \
      --memPoolSize=workspace:2048M --separateProfileRun --dumpProfile --profilingVerbosity=detailed \
      --exportProfile=/ws/${d#"$ws"/}/profile.json --exportLayerInfo=/ws/${d#"$ws"/}/layers.json \
      --exportTimes=/ws/${d#"$ws"/}/times.json > '$d/trtexec.log' 2>&1
    echo \$? > '$d/exit'; kill \$cp"
  log "trtexec n1 exit=$(cat "$d/exit")"
fi

run() {  # run NAME GROUPS CONTROL_ENV [runner 參數...]
  local name=$1 groups=$2 control=$3; shift 3
  local args=("$@")
  local last
  last=$(tail -n 1 "$v2/$name/matrix.log" 2>/dev/null)
  [[ $last == *" MATRIX_DONE ${args[*]}" ]] && return 0
  SEGGPT_GROUPS=$groups SEGGPT_CONTROL_ENV=$control "$here/matrix.sh" "$v2/$name" "${args[@]}"
  log "matrix $name done"
}
baseline=(--mode warm --mode cold --warm-pairs 6 --cold-pairs 6)
run main "$all" "" "${baseline[@]}"
run a2-preallocated "$all" "I35_PY_PREPROCESS=preallocated" "${baseline[@]}"
run a2-postprocess-cached "$ends" "I35_PY_POSTPROCESS=cached" "${baseline[@]}"
run cv2-one-thread "cuda:1 cuda:8" "I35_CV2_THREADS=1" "${baseline[@]}"
run pinned-cpu4-7 "cuda:1 cuda:8" "" "${baseline[@]}" --cpuset 4-7
run iobinding "$ends" "I35_IOBINDING=1" "${baseline[@]}"
run smaps "$all" "" --smaps --mode warm --warm-pairs 2
run long "cuda:1 tensorrt:1" "" --mode long --long-pairs 2
log QUEUE_DONE
