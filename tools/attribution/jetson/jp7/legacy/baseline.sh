#!/usr/bin/env bash
# #46 B：新環境小規模配對 baseline。代表格 = {cuda,tensorrt} × N{1,8} × warm(3 對)+cold(5 對)，不含 sustain。
# 每組 (ep,N) 各自取得量測鎖並通過閘門後才開始；主機 tegrastats 與 GPU devfreq 500 ms 原始樣本、每組前後主機狀態快照。
set -uo pipefail
ws=${SEGGPT_JETSON_WORKSPACE:?請指定獨立的歷史實驗工作區}
repo=${SEGGPT_LEGACY_REPO:?請指定當時版本的 repo}
img=${SEGGPT_JETSON_IMAGE:-seggpt-jetson7:i46}
out=$ws/output/i46-baseline/raw
mkdir -p "$out"; log() { echo "$(date -Iseconds) $*" | tee -a "$out/../baseline.log"; }
state() { { echo "== $1 $(date -Iseconds)"; uptime; nvpmodel -q 2>&1 | head -2
  for p in /sys/devices/system/cpu/cpu0/cpufreq/{scaling_governor,scaling_cur_freq,scaling_max_freq} \
           /sys/class/devfreq/17000000.gpu/{governor,cur_freq,max_freq}; do echo "$p $(cat $p 2>/dev/null)"; done
  for z in /sys/class/thermal/thermal_zone*; do echo "$(cat $z/type) $(cat $z/temp)"; done
  docker ps --format '{{.Names}} {{.Status}}'; } >> "$out/host-state.txt" 2>&1; }
gate() {  # 1 分鐘負載 ≤ 2、GR3D 5 秒平均 ≤ 5%、連續 60 秒成立；登入者只記錄。10 分鐘內不成立就回傳失敗（釋放鎖後重排）
  local quiet=0 deadline=$((SECONDS + 600))
  while [ $quiet -lt 60 ]; do
    [ $SECONDS -ge $deadline ] && { log "gate timeout load=$l gr3d=$g"; return 1; }
    l=$(cut -d' ' -f1 /proc/loadavg)
    g=$(timeout 6 tegrastats --interval 1000 | head -5 | grep -oE 'GR3D_FREQ [0-9]+' | awk '{s+=$2} END{print (NR?s/NR:100)}')
    if awk -v l="$l" -v g="$g" 'BEGIN{exit !(l<=2 && g<=5)}'; then quiet=$((quiet+6)); else quiet=0; log "gate wait load=$l gr3d=$g"; sleep 20; fi
  done; log "gate pass load=$l gr3d=$g users=$(who | wc -l)"; }
for ep in cuda tensorrt; do for n in 1 8; do
  while :; do
    exec 8>"$ws/cache/measure.lock"; flock 8
    printf 'issue=#46 start=%s expected_end=%s task=baseline %s N=%s\n' "$(date -Iseconds)" "$(date -Iseconds -d '+40 min')" "$ep" "$n" > "$ws/cache/measure.owner"
    gate && break
    : > "$ws/cache/measure.owner"; flock -u 8; exec 8>&-; sleep 120
  done
  state "before $ep n$n"
  setsid bash -c 'tegrastats --interval 500 | while IFS= read -r line; do printf "%s\t%s\n" "$(date +%s.%N)" "$line"; done' >> "$out/host-tegrastats.tsv" 2>&1 < /dev/null & tp=$!
  setsid bash -c 'while :; do printf "%s\t%s\n" "$(date +%s.%N)" "$(cat /sys/class/devfreq/17000000.gpu/cur_freq)"; sleep 0.5; done' >> "$out/host-gpufreq.tsv" 2>&1 < /dev/null & fp=$!
  docker run --rm --label seggpt.local=i46 -v "$ws:/ws" -v "$repo:/repo:ro" -w /repo --device nvidia.com/gpu=all --network none \
    -e SEGGPT_TESTSET=/ws/data/testset -e I35_N8_ARENA_BYTES=$((28 * 1024**3)) "$img" \
    python3 -m tools.attribution.jetson.runner /ws/output/i46-baseline/raw /ws/cache/models /ws/cache/target/release/seggpt_rs \
    --ep "$ep" --n "$n" --mode warm --mode cold >> "$out/../runner.log" 2>&1
  log "runner $ep n$n exit=$?"
  kill -TERM -- -$tp -$fp 2>/dev/null; wait $tp $fp 2>/dev/null   # 只停自己這組 tegrastats（setsid 的 process group）
  state "after $ep n$n"; : > "$ws/cache/measure.owner"; flock -u 8; exec 8>&-
  sleep 10
done; done
log BASELINE_DONE
