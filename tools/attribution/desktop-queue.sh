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

case "${1:-}" in
    "")
        phase gpu-resume python3 -m tools.attribution.desktop \
            --data "$workspace/data" --models "$workspace/output/onnx" \
            --contexts "$gpu/contexts" --output "$gpu/results" --resume --run
        ;;
    --resume-after-gpu)
        if [[ ! -s "$track/gpu-resume.exit" || $(cat "$track/gpu-resume.exit") != 0 ]]; then
            printf 'GPU 補跑尚未完成\n' >&2
            exit 1
        fi
        printf '沿用已完成的 GPU 補跑\n'
        ;;
    --resume-retest)
        for completed in stage1 supplement; do
            if [[ ! -s "$track/$completed.exit" || $(cat "$track/$completed.exit") != 0 ]]; then
                printf '尚未完成 %s\n' "$completed" >&2
                exit 1
            fi
        done
        printf '沿用已完成的階段一與補測\n'
        ;;
    *) printf '用法：bash %s [--resume-after-gpu|--resume-retest]\n' "$0" >&2; exit 2 ;;
esac
if [[ ${1:-} != --resume-retest ]]; then
    phase stage1 bash "$repo/tools/attribution/stage1-local-queue.sh" phases
    phase supplement python3 -m tools.attribution.supplement_driver \
        --workspace "$workspace" --contexts "$gpu/contexts" \
        --output "$track/supplement" --run
fi
if [[ -n ${1:-} ]]; then
    phase load-retest python3 -m tools.attribution.retest \
        --source "$gpu/results" --workspace "$workspace" --contexts "$gpu/contexts" \
        --output "$track/retest" --plan "$track/retest-plan.json" \
        --after-success "$track/supplement.exit" --generate-plan --run \
        --rust-binary "$track/timed-bin/seggpt_rs"
fi
