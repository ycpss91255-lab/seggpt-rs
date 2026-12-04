#!/usr/bin/env bash
set -euo pipefail

checkout=$(cd -- "$(dirname -- "$0")/../.." && pwd)
workspace=$(realpath -- "${SEGGPT_JETSON_WORKSPACE:-$HOME/seggpt_rust_ws}")
relative=$(realpath --relative-to="$workspace" "$checkout")
conditions=${1:-AB}
workload=${2:-matrix}
seconds=${3:-600}
[[ "$relative" != .. && "$relative" != ../* ]]
[[ "$conditions" =~ ^(A|B|AB)$ && "$workload" =~ ^(matrix|sustain|sustain-prebuilt)$ ]]
[[ "$seconds" =~ ^[1-9][0-9]*$ ]]
cd "$workspace"

image=${SEGGPT_JETSON_IMAGE:-seggpt-jetson:i11}
torch_image=${SEGGPT_JETSON_TORCH_IMAGE:-seggpt-jetson:torch-i11}
tool_dir="/ws/$relative/rust/jetson"
tool_path="/ws/$relative/tools/deploy_quant"
torch_path="$tool_path:/ws/$relative/src:/ws/$relative/tools/onnx_export"
root="output/jetson-matrix/$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "$root" cache/clocks cache/jetson-models
exec 9>cache/i11-gpu.lock
flock 9

docker_gpu=(docker run --rm --runtime nvidia --network none -v "$workspace:/ws")
runner=/ws/cache/jetson-target/release/seggpt_rs
worker=/ws/cache/jetson-measure-target/release/rust_memory
restore_dir=
for n in 1 2; do
    ln -sfn "../../models/instance_n$n.onnx" "cache/jetson-models/seggpt_n$n.onnx"
done

wait_ack() {
    local mode=$1 request_record=$2 ack="cache/clocks/ack-$1"
    for ((i=0; i<120; i++)); do
        if [[ "$ack" -nt "$request_record" ]] &&
            { [[ "$mode" != dropcaches ]] || grep -qiE '^after(:|[[:space:]]|$)' "$ack"; }; then
            return 0
        fi
        sleep 5
    done
    printf '等待 ack-%s 逾時\n' "$mode" >&2
    return 124
}

restore() {
    [[ -n "$restore_dir" ]] || return 0
    touch "$restore_dir/request-off" cache/clocks/request-off
    wait_ack off "$restore_dir/request-off" || return
    cp cache/clocks/ack-off "$restore_dir/"
    mkdir -p "$restore_dir/restored"
    python3 "$checkout/rust/jetson/snapshot.py" A "$restore_dir/restored"
    restore_dir=
}

trap 'restore' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

sample_meminfo() {
    while true; do
        printf '%s ' "$(date +%s.%N)"
        awk '/^(MemFree|MemAvailable|Cached):/ {printf "%s%sKiB ", $1, $2} END {print ""}' /proc/meminfo
        sleep 0.5
    done
}

record() (
    local condition=$1 dest=$2 collector mem_collector sensor_collector idle_start
    shift 2
    mkdir -p "$dest/before" "$dest/after"
    python3 "$checkout/rust/jetson/snapshot.py" "$condition" "$dest/before"
    if [[ "$condition" == B ]]; then
        cp cache/clocks/ack-on "$dest/"
    fi
    printf "no\n" > "$dest/drop-cache-requested.txt"
    tegrastats --interval 500 > "$dest/tegrastats-500ms.log" 2>&1 &
    collector=$!
    sample_meminfo > "$dest/meminfo-500ms.log" &
    mem_collector=$!
    python3 "$checkout/rust/jetson/sensors.py" > "$dest/sensors-500ms.jsonl" 2> "$dest/sensors.log" &
    sensor_collector=$!
    trap 'kill "$collector" "$mem_collector" "$sensor_collector" 2>/dev/null || true; wait "$collector" "$mem_collector" "$sensor_collector" 2>/dev/null || true' EXIT
    sleep 0.5
    if [[ "$workload" == matrix ]]; then
        idle_start=$(date +%s.%N)
        sleep 15
        printf '{"idle":[%s,%s]}\n' "$idle_start" "$(date +%s.%N)" > "$dest/phases.json"
    fi
    "$@" > "$dest/run.log" 2>&1
    python3 "$checkout/rust/jetson/snapshot.py" "$condition" "$dest/after"
    [[ -s "$dest/tegrastats-500ms.log" && -s "$dest/sensors-500ms.jsonl" ]]
)

run_rust() {
    local ep=$1 n=$2 dest=$3 profile=${4:-level0} cache="$3/engines" build_rc=0
    mkdir -p "$cache" || return
    local -a ep_launch=("${docker_gpu[@]}" -e "SEGGPT_JETSON_TRT_PROFILE=$profile")
    local -a measure=("${ep_launch[@]}" -e "PYTHONPATH=$tool_path" "$image"
        python3 "$tool_dir/measure_run.py" "$worker" "$ep" "bike-packing-n$n"
        /ws/cache/jetson-models "/ws/$cache")
    if [[ "$ep" == tensorrt ]]; then
        if [[ "$profile" != level0 ]]; then
            printf "yes\n" > "$dest/drop-cache-requested.txt" || return
            touch "$dest/request-dropcaches" cache/clocks/request-dropcaches || return
            wait_ack dropcaches "$dest/request-dropcaches" || return
            cp cache/clocks/ack-dropcaches "$dest/" || return
        fi
        date -Iseconds > "$dest/build-start.txt" || return
        "${measure[@]}" > "$dest/cold-empty.json" 2> "$dest/cold-empty.log" || build_rc=$?
        date -Iseconds > "$dest/build-end.txt" || return
        if (( build_rc != 0 )); then
            return "$build_rc"
        fi
        find "$cache" -name '*.engine' -printf '%f %s\n' > "$dest/engine-bytes.txt" || return
        test -s "$dest/engine-bytes.txt" || return
    fi
    "${measure[@]}" > "$dest/cold.json" 2> "$dest/cold.log" || return
    "${ep_launch[@]}" "$image" "$runner" --ep "$ep" --n "$n" \
        --model-dir /ws/cache/jetson-models --engine-cache "/ws/$cache" --output "/ws/$dest/cases"
}

attempt_drop() {
    local n=$1 dest=$2 profile=$3 rc=0
    run_rust tensorrt "$n" "$dest" "$profile" || rc=$?
    printf '%s\n' "$rc" > "$dest/status"
    if [[ "$rc" == 124 ]]; then
        return "$rc"
    fi
}

run_torch() {
    local precision=$1 n=$2 dest=$3
    local -a launch=("${docker_gpu[@]}" -v "$workspace/models:/ws/model:ro"
        -e "PYTHONPATH=$tool_dir:$torch_path" -e SEGGPT_WORKSPACE=/ws
        -e PYTHONDONTWRITEBYTECODE=1 -e OMP_NUM_THREADS=4 -e "SEGGPT_PRECISION=$precision"
        "$torch_image" env -u NVIDIA_TF32_OVERRIDE python3)
    "${launch[@]}" -c 'import sys; from measure_run import run_measurement; run_measurement([sys.executable, *sys.argv[1:]])' \
        "$tool_dir/torch_worker.py" --n "$n" --cold > "$dest/cold.json" 2> "$dest/cold.log"
    "${launch[@]}" "$tool_dir/torch_worker.py" --n "$n" --output "/ws/$dest/cases"
}

prebuilt_cache() {
    local origin=$1
    grep -qiE '^after(:|[[:space:]]|$)' "$origin/ack-dropcaches" || return
    [[ -n $(find "$origin/engines" -maxdepth 1 -type f -name '*.engine' -size +0c -print -quit) ]] || return
    printf '%s/engines\n' "$origin"
}

run_sustain() {
    local mode=$1 dest=$2
    if [[ "$mode" == drop-default ]]; then
        cp "$prebuilt_dir/ack-dropcaches" "$dest/engine-origin-ack-dropcaches"
        find "$prebuilt_engines" -name '*.engine' -printf '%f %s\n' > "$dest/engine-bytes-reused.txt"
        printf '%s\n' "$prebuilt_dir" > "$dest/engine-origin.txt"
        "${docker_gpu[@]}" -v "$workspace/$prebuilt_engines:/ws/$prebuilt_engines:ro" \
            -e SEGGPT_JETSON_TRT_PROFILE=default "$image" \
            python3 "$tool_dir/sustain.py" "/ws/$dest" "$seconds" \
            "$runner" --ep tensorrt --model-dir /ws/cache/jetson-models --engine-cache "/ws/$prebuilt_engines"
    elif [[ "$mode" == torch-fp32 ]]; then
        "${docker_gpu[@]}" -v "$workspace/models:/ws/model:ro" \
            -e "PYTHONPATH=$tool_dir:$torch_path" -e SEGGPT_WORKSPACE=/ws -e PYTHONDONTWRITEBYTECODE=1 \
            -e OMP_NUM_THREADS=4 -e SEGGPT_PRECISION=fp32 "$torch_image" env -u NVIDIA_TF32_OVERRIDE \
            python3 "$tool_dir/sustain.py" "/ws/$dest" "$seconds" python3 "$tool_dir/torch_worker.py"
    else
        "${docker_gpu[@]}" "$image" python3 "$tool_dir/sustain.py" "/ws/$dest" "$seconds" \
            "$runner" --ep "$mode" --model-dir /ws/cache/jetson-models --engine-cache "/ws/$dest/engines"
    fi
}

summarize_deployment() {
    local dest=$1
    "${docker_gpu[@]}" "$image" python3 "$tool_dir/deployment_summary.py" "/ws/$dest" \
        --sensor-stream "/ws/$dest/sensors-500ms.jsonl" > "$dest/deployment.json"
}

summarize() {
    local n=$1 dest=$2 cases=$3
    "${docker_gpu[@]}" -e "PYTHONPATH=$tool_dir" "$image" python3 -c '
import json, sys
from pathlib import Path
from summary import read_case, summarize
n, output = sys.argv[1:]
data = Path("/ws/data")
entries = json.loads((data / "testset/cases.json").read_text())
rows = [read_case(case, data / "torch-fp32", Path(output)) for case in entries if len(case["refs"]) == int(n)]
print(json.dumps({"groups": summarize(rows), "cases": rows}, indent=2))
' "$n" "/ws/$cases" > "$dest/summary.json"
}

run_condition() {
    local condition=$1 mode n dest cases profile
    mkdir -p "$root/$condition"
    if [[ "$condition" == B ]]; then
        restore_dir="$root/B"
        touch "$restore_dir/request-on" cache/clocks/request-on
        wait_ack on "$restore_dir/request-on"
        cp cache/clocks/ack-on "$restore_dir/"
    fi
    if [[ "$workload" != matrix ]]; then
        local -a modes=(cuda tensorrt torch-fp32)
        if [[ "$workload" == sustain-prebuilt ]]; then modes=(drop-default); fi
        for mode in "${modes[@]}"; do
            dest="$root/$condition/$mode/n1"
            record "$condition" "$dest" run_sustain "$mode" "$dest"
            summarize_deployment "$dest"
            printf '%s sustained %s N=1 %s\n' "$condition" "$mode" "$dest"
        done
    else
        for profile in default level3; do
            for n in 1 2; do
                dest="$root/$condition/drop-$profile/n$n"
                record "$condition" "$dest" attempt_drop "$n" "$dest" "$profile"
                if [[ $(cat "$dest/status") == 0 ]]; then
                    summarize "$n" "$dest" "$dest/cases"
                fi
                summarize_deployment "$dest"
                printf '%s drop-%s N=%s %s\n' "$condition" "$profile" "$n" "$dest"
            done
        done
        for mode in cuda tensorrt torch-fp32 torch-tf32; do
            for n in 1 2; do
                dest="$root/$condition/$mode/n$n"
                cases="$dest/cases"
                case "$mode" in
                    torch-*) record "$condition" "$dest" run_torch "${mode#torch-}" "$n" "$dest"; cases="$cases/$mode" ;;
                    *) record "$condition" "$dest" run_rust "$mode" "$n" "$dest" ;;
                esac
                summarize "$n" "$dest" "$cases"
                summarize_deployment "$dest"
                printf '%s %s N=%s %s\n' "$condition" "$mode" "$n" "$dest"
            done
        done
    fi
    touch "$root/$condition/done"
    restore
    if [[ "$condition" == B ]]; then
        for dest in "$root/B/"*/n?; do
            cp "$root/B/ack-off" "$dest/"
        done
    fi
}

if [[ "$workload" == sustain-prebuilt ]]; then
    prebuilt_dir=$(realpath --relative-to="$workspace" "${SEGGPT_JETSON_PREBUILT_RESULTS:?須指定現有 engine 結果目錄}")
    [[ "$prebuilt_dir" != .. && "$prebuilt_dir" != ../* ]]
    prebuilt_engines=$(prebuilt_cache "$prebuilt_dir")
fi
if [[ "$conditions" == *A* ]]; then run_condition A; fi
if [[ "$conditions" == *B* ]]; then run_condition B; fi
