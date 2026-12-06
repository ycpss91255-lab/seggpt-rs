#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

failures=0
check() {
    local name=$1 expected=$2 actual=$3
    if [[ $actual != *"$expected"* ]]; then
        printf '%s：預期包含 %s，實際為 %s\n' "$name" "$expected" "$actual" >&2
        failures=$((failures + 1))
    fi
}

check default-build 'docker buildx build --load --target runtime' "$(just --dry-run 2>&1 || true)"
check build-context '--build-context rust_src=./rust' "$(just --dry-run build 2>&1 || true)"
check run-command 'seggpt-http --ep "$ep" /models "$@"' "$(just --dry-run run instance 2 2>&1 || true)"
check run-cpu 'ep=cpu' "$(just --dry-run run 2>&1 || true)"
check run-gpu 'gpu=(--gpus all)' "$(just --dry-run run 2>&1 || true)"
check test-devel 'devel-test' "$(just --dry-run test 2>&1 || true)"
check test-runtime 'runtime-test' "$(just --dry-run test 2>&1 || true)"

scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
mkdir "$scratch/models"
cat > "$scratch/docker" <<'STUB'
#!/usr/bin/env bash
printf '%s\n' "$@" > "$DOCKER_CALLS"
STUB
chmod +x "$scratch/docker"
export PATH="$scratch:$PATH" MODEL_DIR="$scratch/models" DOCKER_CALLS="$scratch/calls"

SEGGPT_HTTP_EP=cuda just run instance 2
mapfile -t cuda_args < "$DOCKER_CALLS"
check run-gpu-args 'run --rm --gpus all ' "${cuda_args[*]} "

SEGGPT_HTTP_EP=cpu just run instance 2
if grep -Fxq -- '--gpus' "$DOCKER_CALLS"; then
    printf '%s\n' 'run-cpu-args：CPU 模式不得傳入 --gpus' >&2
    failures=$((failures + 1))
fi

: > "$DOCKER_CALLS"
status=0
SEGGPT_HTTP_EP=invalid just run instance 2 || status=$?
if [[ $status != 2 || -s "$DOCKER_CALLS" ]]; then
    printf 'run-invalid-ep：預期退出碼 2 且不呼叫 Docker，實際退出碼 %s\n' "$status" >&2
    failures=$((failures + 1))
fi

exit "$((failures != 0))"
