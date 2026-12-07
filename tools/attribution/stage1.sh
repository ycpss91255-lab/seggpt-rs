#!/usr/bin/env bash
set -euo pipefail

local_mode=false
if [[ ${1:-} == --local ]]; then
    shift
    local_mode=true
    repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)
    if [[ -n ${SEGGPT_I31_WORKSPACE:-} ]]; then
        workspace=$(realpath "$SEGGPT_I31_WORKSPACE")
    else
        workspace=$(cd "$repo" && bash tools/deploy_quant/workspace.sh)
    fi
    track=$(realpath -m "${2:-$repo/.cache/i31-local-stage1}")
    case "$track" in
        "$workspace"/*) ;;
        *) printf '本機產物須位於 %s 下\n' "$workspace" >&2; exit 2 ;;
    esac
    mkdir -p "$track"
    name=seggpt-local-i31
    label=seggpt.local=i31
    python_image="$name:python"
    cli_image="$name:cli"
    data="$workspace/data"
    models="$workspace/output/onnx"
    golden="$workspace/output/torch-fp32"
else
    track="$HOME/seggpt_rs_build/i31"
    repo="$track/repo"
    name=seggpt-remote-i31
    label=seggpt.remote=i31
    python_image="$name:python"
    cli_image="$name:cli"
    data="$track/data"
    models="$track/models"
    golden="$track/golden"
fi
cd "$track"
output="$track/output"

local_ready() {
    local active builder="buildx_buildkit_${name}0" reason previous=
    while :; do
        active=$(docker ps --format '{{.Names}}') || return
        if grep -Fxq -- "$builder" <<< "$active"; then
            docker buildx stop "$name" || return
            active=$(docker ps --format '{{.Names}}') || return
        fi
        if [[ -n "$active" ]]; then
            reason='等待其他容器結束'
        elif ! memory_ok; then
            reason='等待 WSL MemAvailable 達 6 GiB'
        else
            return 0
        fi
        if [[ "$reason" != "$previous" ]]; then
            printf '%s\n' "$reason" >&2
            previous=$reason
        fi
        sleep 5
    done
}

memory_ok() {
    awk '/^MemAvailable:/ {exit ($2 < 6*1024*1024)}' /proc/meminfo
}

local_heavy() {
    local kind=$1 resource=$2 child
    shift 2
    local_ready || return
    nice -n 10 docker "$@" &
    child=$!
    while kill -0 "$child" 2>/dev/null; do
        if ! memory_ok; then
            printf 'WSL MemAvailable 低於 6 GiB，停止 %s\n' "$resource" >&2
            case "$kind" in
                build) docker buildx stop "$resource" || true ;;
                run) docker stop --time 1 "$resource" || true ;;
            esac
            kill "$child" 2>/dev/null || true
            wait "$child" 2>/dev/null || true
            return 6
        fi
        sleep 0.25
    done
    wait "$child"
}

local_build_job() {
    local status=0
    local_heavy build "$name" buildx "$@" || status=$?
    docker buildx stop "$name"
    return "$status"
}

local_deployment_ready() {
    [[ -s "$track/deployment-build.json" ]] &&
        docker image inspect "$name:rust" "$python_image" "$cli_image" >/dev/null 2>&1
}

local_build() {
    local_ready
    if ! docker buildx inspect "$name" >/dev/null 2>&1; then
        printf '[worker.oci]\n  max-parallelism = 1\n' > "$track/buildkitd.toml"
        docker buildx create --name "$name" --driver docker-container \
            --driver-opt memory=16g,memory-swap=16g,cpu-shares=128,restart-policy=no \
            --buildkitd-config "$track/buildkitd.toml"
    fi
    if local_deployment_ready; then
        printf '沿用同批建置的 Rust、Python 與 CLI 映像\n'
    else
        cat "$repo/docker/Dockerfile" "$repo/tools/attribution/Dockerfile.append" > "$track/Dockerfile"
        I31_BAKE_REPO="$repo" I31_BAKE_DOCKERFILE="$track/Dockerfile" \
            local_build_job bake --builder "$name" --load --allow "fs.read=$repo" \
            -f "$repo/tools/attribution/stage1-bake.hcl" \
            --metadata-file "$track/deployment-build.pending.json"
        mv "$track/deployment-build.pending.json" "$track/deployment-build.json"
    fi
    if docker image inspect "$name:trivy" >/dev/null 2>&1; then
        printf '沿用既有 Trivy 映像\n'
    else
        local_build_job build --builder "$name" --load --label "$label" -t "$name:trivy" \
            -f "$repo/tools/deploy_quant/docker/Trivy.Dockerfile" "$repo/tools/deploy_quant/docker"
    fi
}

build() {
    if "$local_mode"; then
        local_build
        return
    fi
    if ! docker buildx inspect "$name" >/dev/null 2>&1; then
        docker buildx create --name "$name" --driver docker-container \
            --driver-opt cpu-quota=6400000 --driver-opt cpu-period=100000
    fi
    cat "$repo/docker/Dockerfile" "$repo/tools/attribution/Dockerfile.append" > "$track/Dockerfile"
    local target tag
    for tag in rust python cli; do
        case "$tag" in
            rust) target=runtime ;;
            python) target=attribution-python ;;
            cli) target=attribution-cli ;;
        esac
        docker buildx build --builder "$name" --load \
            --build-context "rust_src=$repo/rust" --build-context "attribution_src=$repo" \
            --build-arg CARGO_BUILD_JOBS=32 --target "$target" \
            -f "$track/Dockerfile" -t "$name:$tag" "$repo/docker"
    done
    docker buildx build --builder "$name" --load -t "$name:trivy" \
        -f "$repo/tools/deploy_quant/docker/Trivy.Dockerfile" "$repo/tools/deploy_quant/docker"
}

run() {
    local purpose=$1
    shift
    local -a common=(--name "$name-$purpose" --label "$label")
    if "$local_mode"; then
        local_heavy run "$name-$purpose" run --rm --runtime runc "${common[@]}" "$@"
    else
        docker run --rm --runtime runc --cpus 64 "${common[@]}" "$@"
    fi
}

inventory() {
    bash "$repo/tools/attribution/inventory.sh" "$output" "$python_image" "$name:rust"
    run pip-inventory --network none --entrypoint python3 "$python_image" -c '
import importlib.metadata, json
print(json.dumps(sorted(
    ({"name": d.metadata["Name"], "version": d.version}
     for d in importlib.metadata.distributions(path=["/opt/python"])),
    key=lambda entry: entry["name"],
)))
' > "$output/python-pip-list.json"
    run crate-inventory --network none --entrypoint cat "$cli_image" /cargo-tree.txt \
        > "$output/rust-cargo-tree.txt"
    local tag image
    for tag in python rust; do
        image="$name:rust"
        if [[ $tag == python ]]; then image=$python_image; fi
        run "$tag-native" --network none --entrypoint sh "$image" \
            -c 'find /opt/seggpt -type f -exec sha256sum {} + | sort' > "$output/$tag-native.txt"
    done
    diff -u "$output/rust-native.txt" "$output/python-native.txt"
}

scan() {
    mkdir -p "$track/scan" "$output"
    local scan_mount=(-v "$track/scan:/scan")
    local scanner=("$name:trivy")
    if "$local_mode"; then
        scanner=(--entrypoint nice "$name:trivy" -n 10 trivy)
    fi
    run trivy-db "${scan_mount[@]}" "${scanner[@]}" \
        --cache-dir /scan/db image --download-db-only
    run trivy-version --network none "${scan_mount[@]}" "${scanner[@]}" \
        --cache-dir /scan/db --version > "$output/trivy-version.txt"
    date -u +%FT%TZ > "$output/trivy-date.txt"
    local tag image
    for tag in python rust; do
        image="$name:rust"
        if [[ $tag == python ]]; then image=$python_image; fi
        if "$local_mode"; then
            local_heavy archive "$image" image save -o "$track/scan/$tag.tar" "$image"
        else
            docker image save -o "$track/scan/$tag.tar" "$image"
        fi
        run "trivy-$tag" --network none "${scan_mount[@]}" -v "$output:/output" "${scanner[@]}" \
            --cache-dir /scan/db image --skip-db-update --scanners vuln \
            --input "/scan/$tag.tar" --format json --output "/output/trivy-$tag.json"
        rm -- "$track/scan/$tag.tar"
    done
    run deployment-report --network none -v "$output:/output:ro" \
        --entrypoint python3 "$python_image" -m tools.attribution.report /output \
        > "$output/deployment.json"
}

cpu() {
    mkdir -p "$output"
    local mounts=(--network none -e SEGGPT_WORKSPACE=/ws -e SEGGPT_OUTPUT=/output
                  -v "$data:/ws/data:ro" -v "$models:/models:ro" -v "$output:/output")
    test -r "$data/testset/cases.json"
    test -r "$models/seggpt_n1.onnx"
    test -r "$models/seggpt_n2.onnx"
    test -d "$golden"
    if "$local_mode"; then
        run python-cpu "${mounts[@]}" --entrypoint nice "$python_image" \
            -n 10 python3 -m tools.attribution.inference --models /models --output /output/python-cpu
        run rust-cpu "${mounts[@]}" --entrypoint nice "$cli_image" \
            -n 10 seggpt_rs --ep cpu --model-dir /models --dump-preproc --output /output/rust-cpu
    else
        run python-cpu "${mounts[@]}" "$python_image" --models /models --output /output/python-cpu
        run rust-cpu "${mounts[@]}" "$cli_image" --ep cpu --model-dir /models \
            --dump-preproc --output /output/rust-cpu
    fi
    run accuracy "${mounts[@]}" -v "$golden:/golden:ro" --entrypoint python3 \
        "$python_image" -m tools.attribution.accuracy --python /output/python-cpu \
        --rust /output/rust-cpu --golden /golden --output /output/accuracy.json
}

local_cleanup() {
    local namespace resource_label ids tags
    local_ready
    for namespace in seggpt-local-i31 seggpt-i31-desktop; do
        case "$namespace" in
            seggpt-local-i31) resource_label=seggpt.local=i31 ;;
            seggpt-i31-desktop) resource_label=seggpt.desktop=i31 ;;
        esac
        if docker buildx inspect "$namespace" >/dev/null 2>&1; then
            docker buildx rm "$namespace"
        fi
        ids=$(docker ps -aq --filter "label=$resource_label")
        if [[ -n "$ids" ]]; then xargs -r docker rm <<< "$ids"; fi
        ids=$(docker volume ls -q --filter "label=$resource_label")
        if [[ -n "$ids" ]]; then xargs -r docker volume rm <<< "$ids"; fi
        tags=$(docker image ls --format '{{.Repository}}:{{.Tag}}' \
            | awk -v prefix="$namespace:" 'index($0, prefix) == 1')
        if [[ -n "$tags" ]]; then xargs -r docker image rm <<< "$tags"; fi
        printf '$ docker ps -a --filter label=%s\n' "$resource_label"
        docker ps -a --filter "label=$resource_label"
        printf '$ docker volume ls --filter label=%s\n' "$resource_label"
        docker volume ls --filter "label=$resource_label"
        printf "$ docker images '%s*'\n" "$namespace"
        docker images "$namespace*"
    done
    printf '%s\n' '$ docker buildx ls（僅列 i31 專屬 builder）'
    docker buildx ls --format '{{.Name}}' \
        | awk '$1 ~ /^(seggpt-local-i31|seggpt-i31-desktop)\*?$/'
}

cleanup() {
    if "$local_mode"; then
        local_cleanup
        return
    fi
    local owned tag
    owned=$(docker ps -aq --filter label=seggpt.remote=i31)
    if [[ -n "$owned" ]]; then
        xargs -r docker rm -f <<< "$owned"
    fi
    if docker buildx inspect "$name" >/dev/null 2>&1; then
        docker buildx rm "$name"
    fi
    owned=$(docker volume ls -q --filter label=seggpt.remote=i31)
    if [[ -n "$owned" ]]; then
        xargs -r docker volume rm <<< "$owned"
    fi
    for tag in rust python cli trivy; do
        if docker image inspect "$name:$tag" >/dev/null 2>&1; then
            docker image rm "$name:$tag"
        fi
    done
    cd "$HOME"
    rm -rf -- "$track"
    printf '%s\n' '$ docker ps -a --filter label=seggpt.remote=i31'
    docker ps -a --filter label=seggpt.remote=i31
    printf '%s\n' '$ docker images seggpt-remote-i31'
    docker images "$name"
    printf '%s\n' '$ docker volume ls --filter label=seggpt.remote=i31'
    docker volume ls --filter label=seggpt.remote=i31
    printf '%s\n' '$ docker buildx ls --filter name=seggpt-remote-i31'
    docker buildx ls --format '{{.Name}}' | awk -v name="$name" '$1 == name'
    printf '%s\n' '$ test ! -e ~/seggpt_rs_build/i31'
    test ! -e "$track"
}

case "${1:-}" in
    build|inventory|scan|cpu|cleanup) "$1" ;;
    *) printf '用法：bash %s [--local] {build|inventory|scan|cpu|cleanup} [本機產物目錄]\n' "$0" >&2; exit 2 ;;
esac
