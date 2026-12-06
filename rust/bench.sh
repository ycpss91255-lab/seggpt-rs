#!/usr/bin/env bash
set -euo pipefail

if [[ "${1:-}" == --plan ]]; then
    mode=${2:-full}
else
    mode=${SEGGPT_BENCH_MODE:-full}
fi
case "$mode" in
    full|"")
        variants=(rust-cuda rust-cuda-tf32 rust-tensorrt)
        offsets=(0 1 2)
        out_name=output/rust-interleaved
        ;;
    fp16)
        variants=(rust-tensorrt-fp16 rust-tensorrt rust-cuda-tf32)
        offsets=(0 1 2)
        out_name=output/rust-fp16-interleaved
        ;;
    *) echo "量測模式必須為 full 或 fp16" >&2; exit 1 ;;
esac

plan() {
    local offset
    for offset in "${offsets[@]}"; do
        echo "${variants[*]:offset} ${variants[*]:0:offset}" | sed 's/ $//'
    done
}

if [[ "${1:-}" == --plan ]]; then
    plan
    exit
fi

workspace=$(realpath "${1:?需要 workspace}")
rust=$(realpath "${2:?需要 Rust 目錄}")
container_path() {
    local relative
    relative=$(realpath --relative-to="$workspace" "$1")
    case "$relative" in
        ..|../*) echo "checkout 必須位於 workspace 內" >&2; return 1 ;;
    esac
    printf '/ws/%s\n' "$relative"
}
rust_inside=$(container_path "$rust")
: "${SEGGPT_TRT10_LIB_DIR:?需要容器內 TensorRT 10 函式庫目錄}"
if [[ "${SEGGPT_BENCH_RESUME:-0}" == 1 ]]; then
    test -d "$workspace/$out_name"
else
    mkdir "$workspace/$out_name"
fi

container=(nice -n 10 docker run --cpus=4 --rm -v "$workspace:/ws" --device /dev/dxg
    -v /usr/lib/wsl:/usr/lib/wsl:ro -e SEGGPT_WORKSPACE=/ws
    -e PYTHONDONTWRITEBYTECODE=1 -e TMPDIR=/ws/.cache
    -e XDG_CACHE_HOME=/ws/.cache -e LD_LIBRARY_PATH=/usr/lib/wsl/lib
    -e SEGGPT_TRT10_LIB_DIR seggpt-rust-spike:local)

measure() {
    local variant=$1 round_output=$2 sweep_n=${3:-} busy
    local -a options=() command=()
    if [[ -n "$sweep_n" ]]; then options=(--sweep --n "$sweep_n"); fi
    busy=$(docker ps --filter ancestor=seggpt-rust-spike:local --format '{{.ID}}')
    if [[ -n "$busy" ]]; then
        echo "GPU 尚有 SegGPT 容器在執行" >&2
        return 1
    fi
    command=(bash "$rust_inside/ort-env.sh" /ws/.cache/issue36-target/release/seggpt_rs
        --ep "${variant#rust-}" --output "$round_output/$variant")
    if [[ -z "$sweep_n" && "$round_output" == */round-1 ]]; then options+=(--dump-preproc); fi

    "${container[@]}" "${command[@]}" "${options[@]}"
}

expected_cases=40
if [[ "$mode" == fp16 ]]; then expected_cases=4; fi

round=0
while read -r -a order; do
    round=$((round + 1))
    round_output="/ws/$out_name/round-$round"
    mkdir -p "$workspace/$out_name/round-$round"
    for variant in "${order[@]}"; do
        variant_dir="$workspace/$out_name/round-$round/$variant"
        if [[ "${SEGGPT_BENCH_RESUME:-0}" == 1 && -d "$variant_dir" ]] &&
            [[ $(find "$variant_dir" -mindepth 2 -maxdepth 2 -name latency.json | wc -l) == "$expected_cases" ]]; then
            printf '保留已完成的第 %s 輪，%s\n' "$round" "$variant"
            continue
        fi
        printf '第 %s 輪，%s\n' "$round" "$variant"
        {
            if [[ "$mode" != fp16 ]]; then measure "$variant" "$round_output"; fi
            for n in 1 2 4 8; do measure "$variant" "$round_output" "$n"; done
        } 2>&1 | tee -a "$workspace/$out_name/round-$round/$variant.log"
    done
done < <(plan)
