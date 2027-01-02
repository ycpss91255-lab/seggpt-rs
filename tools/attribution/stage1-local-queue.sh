#!/usr/bin/env bash
set -euo pipefail

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)
track="$repo/.cache/i31-local-stage1"
gpu_status="$repo/.cache/i31-desktop-run/measure.exit"
mkdir -p "$track"

case "${1:-run}" in
    run)
        trap 'printf "%s\n" "$?" > "$track/stage1.exit"' EXIT
        printf '等待階段二桌機 GPU 佇列結束\n'
        until [[ -s "$gpu_status" ]]; do sleep 5; done
        printf '階段二佇列結束，狀態 %s\n' "$(cat "$gpu_status")"
        ;;
    phases)
        trap 'printf "%s\n" "$?" > "$track/stage1.exit"' EXIT
        ;;
    cleanup)
        if [[ ! -s "$gpu_status" ]] || [[ ! -s "$track/stage1.exit" ]]; then
            printf 'GPU 與階段一本機佇列都結束後才可清理\n' >&2
            exit 1
        fi
        ;;
    *) printf '用法：bash %s [run|phases|cleanup]\n' "$0" >&2; exit 2 ;;
esac

# 與 desktop.py 使用相同的鎖，涵蓋所有本機階段一工作。
lock="$repo/.cache/i31-desktop.lock"
if [[ -n ${SEGGPT_I31_LOCK_FD:-} ]]; then
    test "/proc/self/fd/$SEGGPT_I31_LOCK_FD" -ef "$lock"
    flock "$SEGGPT_I31_LOCK_FD"
else
    exec 9>> "$lock"
    flock 9
fi
if [[ ${1:-run} == cleanup ]]; then
    bash "$repo/tools/attribution/stage1.sh" --local cleanup "$track" | tee "$track/cleanup.log"
    exit
fi

phase_complete() {
    local phase=$1 artifact
    local -a artifacts
    [[ -s "$track/$phase.exit" && $(cat "$track/$phase.exit") == 0 ]] || return 1
    case "$phase" in
        build)
            [[ -s "$track/deployment-build.json" ]] &&
                docker image inspect seggpt-local-i31:rust seggpt-local-i31:python \
                    seggpt-local-i31:cli seggpt-local-i31:trivy >/dev/null 2>&1
            return
            ;;
        inventory) artifacts=(python-image.json rust-image.json python-layers.jsonl rust-layers.jsonl
                              python-pip-list.json rust-cargo-tree.txt python-native.txt rust-native.txt) ;;
        scan) artifacts=(trivy-version.txt trivy-date.txt trivy-python.json trivy-rust.json deployment.json) ;;
        cpu) artifacts=(accuracy.json) ;;
    esac
    if [[ -e "$track/deployment-build.json" && ! "$track/$phase.exit" -nt "$track/deployment-build.json" ]]; then
        return 1
    fi
    for artifact in "${artifacts[@]}"; do
        [[ -s "$track/output/$artifact" ]] || return 1
    done
}

for phase in build inventory scan cpu; do
    if phase_complete "$phase"; then
        printf '%s 已完成 %s，沿用產物\n' "$(date -u +%FT%TZ)" "$phase"
        continue
    fi
    printf '%s 開始 %s\n' "$(date -u +%FT%TZ)" "$phase"
    status=0
    nice -n 10 bash "$repo/tools/attribution/stage1.sh" --local "$phase" "$track" \
        > "$track/$phase.log" 2>&1 || status=$?
    printf '%s\n' "$status" > "$track/$phase.exit"
    if (( status != 0 )); then
        printf '%s 失敗（%s），見 %s/%s.log\n' "$phase" "$status" "$track" "$phase" >&2
        exit "$status"
    fi
done
