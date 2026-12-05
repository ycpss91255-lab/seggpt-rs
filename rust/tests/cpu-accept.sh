#!/usr/bin/env bash
set -euo pipefail

rust_dir=$(realpath "$(dirname "$0")/..")
checkout=$(dirname "$rust_dir")
scratch=$(mktemp -d)
trap 'rm -r "$scratch"' EXIT
mkdir "$scratch/bin"

cat > "$scratch/bin/docker" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
printf '%q ' "$@" >> "$CPU_ACCEPT_CALLS"
printf '\n' >> "$CPU_ACCEPT_CALLS"
if [[ ${CPU_ACCEPT_FAIL_INFER:-0} == 1 && " $* " == *" --ep cpu "* ]]; then
    exit 42
fi
STUB
chmod +x "$scratch/bin/docker"

export PATH="$scratch/bin:$PATH" CPU_ACCEPT_CALLS="$scratch/calls"
export SEGGPT_WORKSPACE="$checkout"

expected() {
    local command=$1
    shift
    printf '%q ' "$command" "$@"
    printf '\n'
}

assert_calls() {
    if ! diff -u "$scratch/expected" "$CPU_ACCEPT_CALLS"; then
        printf 'CPU 驗收的 Docker 呼叫與預期不符\n' >&2
        exit 1
    fi
}

check_success() {
    local justfile=$1
    shift
    local args=()
    if [[ $# -gt 0 ]]; then
        args+=(--case "$1")
    fi
    : > "$CPU_ACCEPT_CALLS"
    if ! just --justfile "$justfile" cpu-accept "$@"; then
        printf 'CPU 驗收 recipe 應能執行成功\n' >&2
        exit 1
    fi
    {
        expected build --target runtime -t seggpt-i24-cpu:local "$rust_dir"
        expected run --rm --network none -v "$checkout:/ws" --entrypoint seggpt_rs \
            seggpt-i24-cpu:local --ep cpu --dump-preproc "${args[@]}"
        expected run --rm --network none -v "$checkout:/ws" -e PYTHONDONTWRITEBYTECODE=1 \
            seggpt-rust-spike:local python /ws/tools/rust_compare/compare.py --cpu "${args[@]}"
    } > "$scratch/expected"
    assert_calls
}

check_success "$rust_dir/justfile"
check_success "$rust_dir/justfile" hmbb

: > "$CPU_ACCEPT_CALLS"
if CPU_ACCEPT_FAIL_INFER=1 just --justfile "$rust_dir/justfile" cpu-accept hmbb; then
    printf 'CPU 推論失敗時 recipe 應回傳錯誤\n' >&2
    exit 1
fi
sed -i '$d' "$scratch/expected"
assert_calls

check_success "$checkout/justfile"
check_success "$checkout/justfile" hmbb
