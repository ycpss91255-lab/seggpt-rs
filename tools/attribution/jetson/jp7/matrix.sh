#!/usr/bin/env bash
# #46 JetPack 7 配對矩陣驅動（Jetson 主機上執行）。
# 用法：matrix.sh OUTPUT [runner 參數...]，例如 matrix.sh <workspace>/output/i46-v2/main --mode warm --mode cold
# 環境變數：
#   SEGGPT_GROUPS        依序執行的 EP:N 組，預設 "cuda:1 cuda:8 tensorrt:1 tensorrt:8"
#   SEGGPT_CONTROL_ENV   單一變因對照，傳入兩端 worker 容器，例如 "I35_CV2_THREADS=1"
# 每組：取得共用量測鎖 → 閘門（1 分鐘負載 ≤ 2、GR3D ≤ 5%，連續 60 秒；who 記錄）→ 主機 tegrastats、
# GPU／EMC devfreq、CPU policy 頻率 500 ms 原始樣本 → runner（逐程序檢查他人 CPU 與登入者，被標記就重跑）。
set -uo pipefail
out=${1:?用法：matrix.sh OUTPUT [runner 參數...]}; shift
# 明確指定模式時，只補該模式需要的預設值，讓完成標記與佇列參數一致。
modes=" $* "
if [[ $modes != *" --mode "* && $modes != *" --mode="* ]]; then
  modes=" --mode warm --mode cold "
fi
if [[ $modes == *" --mode warm "* || $modes == *" --mode=warm "* ]]; then
  case " $* " in *" --warm-pairs "*|*" --warm-pairs="*) ;; *) set -- --warm-pairs 6 "$@" ;; esac
fi
if [[ $modes == *" --mode cold "* || $modes == *" --mode=cold "* ]]; then
  case " $* " in *" --cold-pairs "*|*" --cold-pairs="*) ;; *) set -- --cold-pairs 6 "$@" ;; esac
fi
ws=${SEGGPT_JETSON_WORKSPACE:-$HOME/seggpt_rust_ws}
repo=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
img=${SEGGPT_JETSON_IMAGE:-seggpt-jetson7:i46}
rust=$ws/cache/target-round2/release/seggpt_rs
mkdir -p "$out"
log() { echo "$(date -Iseconds) $*" | tee -a "$out/matrix.log"; }
state() { { echo "== $1 $(date -Iseconds)"; uptime; who; nvpmodel -q 2>&1 | head -2
  for p in /sys/devices/system/cpu/cpufreq/policy*/{scaling_governor,scaling_cur_freq,scaling_max_freq} \
           /sys/class/devfreq/{17000000.gpu,bwmgr}/{governor,cur_freq,max_freq}; do echo "$p $(cat "$p" 2>/dev/null)"; done
  for z in /sys/class/thermal/thermal_zone*; do echo "$(cat "$z/type") $(cat "$z/temp" 2>/dev/null)"; done
  docker ps --format '{{.Names}} {{.Status}}'; } >> "$out/host-state.txt" 2>&1; }
gate() {
  local quiet=0 deadline=$((SECONDS + 600)) l g
  while [ $quiet -lt 60 ]; do
    [ $SECONDS -ge $deadline ] && { log "gate timeout load=$l gr3d=$g"; return 1; }
    l=$(cut -d' ' -f1 /proc/loadavg)
    g=$(timeout 6 tegrastats --interval 1000 | head -5 | grep -oE 'GR3D_FREQ [0-9]+' | awk '{s+=$2} END{print (NR?s/NR:100)}')
    if awk -v l="$l" -v g="$g" 'BEGIN{exit !(l<=2 && g<=5)}'; then quiet=$((quiet + 6))
    else quiet=0; log "gate wait load=$l gr3d=$g"; sleep 20; fi
  done
  log "gate pass load=$l gr3d=$g users=$(who | awk '{print $1}' | sort -u | tr '\n' ' ')"
}
groups=${SEGGPT_GROUPS:-cuda:1 cuda:8 tensorrt:1 tensorrt:8}
control=()
for item in ${SEGGPT_CONTROL_ENV:-}; do control+=(-e "$item"); done
{ echo "repo $(git -C "$repo" rev-parse HEAD)"; sha256sum "$rust" "$ws"/cache/models/*.onnx;
  for n in 1 2 4 8; do sha256sum "$(readlink -f "$ws/cache/models/engine_n$n.engine")"; done
  echo "groups $groups"; echo "control ${SEGGPT_CONTROL_ENV:-none}"; echo "runner $*"; } > "$out/inputs.txt" 2>&1
for group in $groups; do
  ep=${group%%:*}; n=${group##*:}
  while :; do
    exec 8>"$ws/cache/measure.lock" || exit 1; flock 8 || exit 1
    printf 'issue=#46 start=%s expected_end=%s task=matrix %s %s N=%s\n' "$(date -Iseconds)" \
      "$(date -Iseconds -d "+$([ "$n" = 8 ] && echo 150 || echo 60) min")" "$(basename "$out")" "$ep" "$n" > "$ws/cache/measure.owner"
    gate && break
    : > "$ws/cache/measure.owner"; flock -u 8; exec 8>&-; sleep 120
  done
  state "before $ep n$n"
  setsid bash -c 'tegrastats --interval 500 | while IFS= read -r line; do printf "%s\t%s\n" "$(date +%s.%N)" "$line"; done' \
    >> "$out/host-tegrastats.tsv" 2>&1 < /dev/null & tp=$!
  setsid bash -c 'while :; do printf "%s\t%s\t%s\t%s\n" "$(date +%s.%N)" "$(cat /sys/class/devfreq/17000000.gpu/cur_freq)" \
    "$(cat /sys/class/devfreq/bwmgr/cur_freq)" "$(cat /sys/devices/system/cpu/cpufreq/policy*/scaling_cur_freq | tr "\n" " ")"; sleep 0.5; done' \
    >> "$out/host-clocks.tsv" 2>&1 < /dev/null & fp=$!
  docker run --rm --label seggpt.local=i46 -v "$ws:/ws" -v "$repo:/repo:ro" -w /repo \
    -v /run/utmp:/host/utmp:ro -e SEGGPT_HOST_USER="$(id -un)" \
    --device nvidia.com/gpu=all --network none -e SEGGPT_WORKSPACE=/ws -e SEGGPT_TESTSET=/ws/data/testset \
    -e SEGGPT_N8_ARENA_BYTES=$((28 * 1024**3)) "${control[@]}" "$img" \
    python3 -m tools.attribution.jetson.runner "/ws/${out#"$ws"/}/raw" /ws/cache/models \
    "/ws/${rust#"$ws"/}" --ep "$ep" --n "$n" "$@" >> "$out/runner.log" 2>&1
  rc=$?
  log "runner $ep n$n exit=$rc"
  kill -TERM -- -"$tp" -"$fp" 2>/dev/null; wait "$tp" "$fp" 2>/dev/null
  state "after $ep n$n"; : > "$ws/cache/measure.owner"; flock -u 8; exec 8>&-
  [ "$rc" -eq 0 ] || exit "$rc"
  sleep 10
done
log "MATRIX_DONE $*"
