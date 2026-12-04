#!/usr/bin/env bash
set -euo pipefail

checkout=$(cd -- "$(dirname -- "$0")/../.." && pwd)
workspace=$(realpath -- "${SEGGPT_JETSON_WORKSPACE:-$HOME/seggpt_rust_ws}")
relative=$(realpath --relative-to="$workspace" "$checkout")
conditions=${1:-AB}
[[ "$relative" != .. && "$relative" != ../* ]]
[[ "$conditions" =~ ^(A|B|AB)$ ]]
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
    local mode=$1
    for ((i=0; i<120; i++)); do
        if [[ cache/clocks/ack-$mode -nt cache/clocks/request-$mode ]]; then
            return 0
        fi
        sleep 5
    done
    printf '等待 ack-%s 逾時\n' "$mode" >&2
    return 1
}

restore() {
    [[ -n "$restore_dir" ]] || return 0
    touch cache/clocks/request-off
    wait_ack off || return
    cp cache/clocks/ack-off "$restore_dir/"
    mkdir -p "$restore_dir/restored"
    python3 "$checkout/rust/jetson/snapshot.py" A "$restore_dir/restored"
    restore_dir=
}

trap 'restore' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

record() (
    local condition=$1 dest=$2 collector
    shift 2
    mkdir -p "$dest/before" "$dest/after"
    python3 "$checkout/rust/jetson/snapshot.py" "$condition" "$dest/before"
    if [[ "$condition" == B ]]; then
        cp cache/clocks/ack-on "$dest/"
    fi
    tegrastats --interval 500 > "$dest/tegrastats-500ms.log" 2>&1 &
    collector=$!
    trap 'kill "$collector" 2>/dev/null || true; wait "$collector" 2>/dev/null || true' EXIT
    sleep 0.5
    "$@" > "$dest/run.log" 2>&1
    python3 "$checkout/rust/jetson/snapshot.py" "$condition" "$dest/after"
    [[ -s "$dest/tegrastats-500ms.log" ]]
)

run_rust() {
    local ep=$1 n=$2 dest=$3 cache="$root/$4/$1/n$2/engines"
    mkdir -p "$cache"
    local -a measure=("${docker_gpu[@]}" -e "PYTHONPATH=$tool_path" "$image"
        python3 "$tool_dir/measure_run.py" "$worker" "$ep" "bike-packing-n$n"
        /ws/cache/jetson-models "/ws/$cache")
    if [[ "$ep" == tensorrt ]]; then
        "${measure[@]}" > "$dest/cold-empty.json" 2> "$dest/cold-empty.log"
        find "$cache" -name '*.engine' -printf '%f %s\n' > "$dest/engine-bytes.txt"
        test -s "$dest/engine-bytes.txt"
    fi
    "${measure[@]}" > "$dest/cold.json" 2> "$dest/cold.log"
    "${docker_gpu[@]}" "$image" "$runner" --ep "$ep" --n "$n" \
        --model-dir /ws/cache/jetson-models --engine-cache "/ws/$cache" --output "/ws/$dest/cases"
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
    local condition=$1 mode n dest cases
    mkdir -p "$root/$condition"
    if [[ "$condition" == B ]]; then
        restore_dir="$root/B"
        touch cache/clocks/request-on
        wait_ack on
        cp cache/clocks/ack-on "$restore_dir/"
    fi
    for mode in cuda tensorrt torch-fp32 torch-tf32; do
        for n in 1 2; do
            dest="$root/$condition/$mode/n$n"
            cases="$dest/cases"
            case "$mode" in
                torch-*) record "$condition" "$dest" run_torch "${mode#torch-}" "$n" "$dest"; cases="$cases/$mode" ;;
                *) record "$condition" "$dest" run_rust "$mode" "$n" "$dest" "$condition" ;;
            esac
            summarize "$n" "$dest" "$cases"
            printf '%s %s N=%s %s\n' "$condition" "$mode" "$n" "$dest"
        done
    done
    touch "$root/$condition/done"
    restore
    if [[ "$condition" == B ]]; then
        for dest in "$root/B/"*/n?; do
            cp "$root/B/ack-off" "$dest/"
        done
    fi
}

if [[ "$conditions" == *A* ]]; then run_condition A; fi
if [[ "$conditions" == *B* ]]; then run_condition B; fi
