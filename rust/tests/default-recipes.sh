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

scratch=$(mktemp -d "${TMPDIR:-/tmp}/seggpt-recipes.XXXXXXXX")
trap 'rm -rf -- "$scratch"' EXIT
mkdir "$scratch/models"
cat > "$scratch/docker" <<'STUB'
#!/usr/bin/env bash
printf '%s\n' "$@" > "$DOCKER_CALLS"
STUB
chmod +x "$scratch/docker"
export PATH="$scratch:$PATH" MODEL_DIR="$scratch/models" DOCKER_CALLS="$scratch/calls"
unset SEGGPT_HTTP_GPU_FLAGS

check run-dxg-path '/dev/dxg' "$(just --dry-run run 2>&1 || true)"
sed "s|/dev/dxg|$scratch/dxg|g" justfile > "$scratch/justfile"
run_recipe() {
    just --justfile "$scratch/justfile" run instance 2
}

SEGGPT_HTTP_EP=cuda run_recipe
mapfile -t cuda_args < "$DOCKER_CALLS"
check run-gpu-args 'run --rm --gpus all ' "${cuda_args[*]} "

touch "$scratch/dxg"
SEGGPT_HTTP_EP=cuda run_recipe
mapfile -t wsl_args < "$DOCKER_CALLS"
check run-wsl-device-args "run --rm --device $scratch/dxg " "${wsl_args[*]} "
check run-wsl-library-mount '-v /usr/lib/wsl:/usr/lib/wsl:ro ' "${wsl_args[*]} "

SEGGPT_HTTP_EP=cuda SEGGPT_HTTP_GPU_FLAGS='--device /dev/custom' run_recipe
mapfile -t override_args < "$DOCKER_CALLS"
check run-gpu-override 'run --rm --device /dev/custom -p ' "${override_args[*]} "

SEGGPT_HTTP_EP=cpu SEGGPT_HTTP_GPU_FLAGS='--device /dev/custom' run_recipe
if grep -Eqx -- '--gpus|--device' "$DOCKER_CALLS"; then
    printf '%s\n' 'run-cpu-ignores-gpu-override：CPU 模式不得傳入 GPU 參數' >&2
    failures=$((failures + 1))
fi

SEGGPT_ORT_INTRA_OP_THREADS=4 SEGGPT_ORT_INTER_OP_THREADS=2 run_recipe
mapfile -t thread_args < "$DOCKER_CALLS"
check run-forwards-ort-thread-env '-e SEGGPT_ORT_INTRA_OP_THREADS -e SEGGPT_ORT_INTER_OP_THREADS ' "${thread_args[*]} "
SEGGPT_MEMORY_EXPERIMENT=no-cpu-arena run_recipe
mapfile -t arena_args < "$DOCKER_CALLS"
check run-forwards-no-cpu-arena '-e SEGGPT_MEMORY_EXPERIMENT ' "${arena_args[*]} "

: > "$DOCKER_CALLS"
status=0
SEGGPT_HTTP_EP=invalid run_recipe || status=$?
if [[ $status != 2 || -s "$DOCKER_CALLS" ]]; then
    printf 'run-invalid-ep：預期退出碼 2 且不呼叫 Docker，實際退出碼 %s\n' "$status" >&2
    failures=$((failures + 1))
fi

check trt-context-build-target 'docker buildx build --load --target native' "$(just --dry-run trt-context-image 2>&1 || true)"
check trt-context-build-context '--build-context rust_src=./rust' "$(just --dry-run trt-context-image 2>&1 || true)"

mkdir "$scratch/output"
if just --justfile "$scratch/justfile" trt-context "$MODEL_DIR" "$scratch/output"; then
    mapfile -t trt_args < "$DOCKER_CALLS"
else
    trt_args=()
fi
check trt-context-invocation "--device $scratch/dxg -v /usr/lib/wsl:/usr/lib/wsl:ro " "${trt_args[*]} "
check trt-context-input "src=$MODEL_DIR,dst=/models,readonly " "${trt_args[*]} "
check trt-context-output "src=$scratch/output,dst=/context " "${trt_args[*]} "
check trt-context-tf32 '-e NVIDIA_TF32_OVERRIDE=0 ' "${trt_args[*]} "
check trt-context-python 'python /tools/prebuild.py /models /context --model-prefix instance ' "${trt_args[*]} "

exit "$((failures != 0))"
