#!/usr/bin/env bash
set -euo pipefail

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)
cd "$repo"
workspace=${SEGGPT_I31_WORKSPACE:-$(bash tools/deploy_quant/workspace.sh)}
gpu="$repo/.cache/i31-desktop-run"
track="$repo/.cache/i31-sequence"
mkdir -p "$track"

exec 9>> "$repo/.cache/i31-desktop.lock"
flock 9
export SEGGPT_I31_LOCK_FD=9
export SEGGPT_I31_WORKSPACE="$workspace"
trap 'printf "%s\n" "$?" > "$track/sequence.exit"' EXIT

phase() {
    local name=$1 status=0
    shift
    printf '%s 開始 %s\n' "$(date -u +%FT%TZ)" "$name"
    nice -n 10 "$@" > "$track/$name.log" 2>&1 || status=$?
    printf '%s\n' "$status" > "$track/$name.exit"
    return "$status"
}

phase gpu-resume python3 -m tools.attribution.desktop \
    --data "$workspace/data" --models "$workspace/output/onnx" \
    --contexts "$gpu/contexts" --output "$gpu/results" --resume --run
phase stage1 bash "$repo/tools/attribution/stage1-local-queue.sh" phases
phase supplement python3 -m tools.attribution.supplement_driver \
    --workspace "$workspace" --contexts "$gpu/contexts" \
    --output "$track/supplement" --run
