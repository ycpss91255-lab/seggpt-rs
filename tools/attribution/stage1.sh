#!/usr/bin/env bash
set -euo pipefail

track="$HOME/seggpt_rs_build/i31"
cd "$track"
repo="$track/repo"
output="$track/output"
name=seggpt-remote-i31

build() {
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
    docker run --rm --runtime runc --cpus 64 --name "$name-$purpose" --label seggpt.remote=i31 "$@"
}

inventory() {
    bash "$repo/tools/attribution/inventory.sh" "$output"
    run pip-inventory --network none --entrypoint python3 "$name:python" -c '
import importlib.metadata, json
print(json.dumps(sorted(
    ({"name": d.metadata["Name"], "version": d.version}
     for d in importlib.metadata.distributions(path=["/opt/python"])),
    key=lambda entry: entry["name"],
)))
' > "$output/python-pip-list.json"
    run crate-inventory --network none --entrypoint cat "$name:cli" /cargo-tree.txt \
        > "$output/rust-cargo-tree.txt"
    local tag
    for tag in python rust; do
        run "$tag-native" --network none --entrypoint sh "$name:$tag" \
            -c 'find /opt/seggpt -type f -exec sha256sum {} + | sort' > "$output/$tag-native.txt"
    done
    diff -u "$output/rust-native.txt" "$output/python-native.txt"
}

scan() {
    mkdir -p "$track/scan" "$output"
    local scan_mount=(-v "$track/scan:/scan")
    run trivy-db "${scan_mount[@]}" "$name:trivy" \
        --cache-dir /scan/db image --download-db-only
    run trivy-version --network none "${scan_mount[@]}" "$name:trivy" \
        --cache-dir /scan/db --version > "$output/trivy-version.txt"
    date -u +%FT%TZ > "$output/trivy-date.txt"
    local tag
    for tag in python rust; do
        docker image save -o "$track/scan/$tag.tar" "$name:$tag"
        run "trivy-$tag" --network none "${scan_mount[@]}" -v "$output:/output" "$name:trivy" \
            --cache-dir /scan/db image --skip-db-update --scanners vuln \
            --input "/scan/$tag.tar" --format json --output "/output/trivy-$tag.json"
        rm -- "$track/scan/$tag.tar"
    done
    run deployment-report --network none -v "$output:/output:ro" \
        --entrypoint python3 "$name:python" -m tools.attribution.report /output \
        > "$output/deployment.json"
}

cpu() {
    mkdir -p "$output"
    local mounts=(--network none -e SEGGPT_WORKSPACE=/ws -e SEGGPT_OUTPUT=/output
                  -v "$track/data:/ws/data:ro" -v "$track/models:/models:ro" -v "$output:/output")
    test -r "$track/data/testset/cases.json"
    test -r "$track/models/seggpt_n1.onnx"
    test -r "$track/models/seggpt_n2.onnx"
    test -d "$track/golden"
    run python-cpu "${mounts[@]}" "$name:python" --models /models --output /output/python-cpu
    run rust-cpu "${mounts[@]}" "$name:cli" --ep cpu --model-dir /models \
        --dump-preproc --output /output/rust-cpu
    run accuracy "${mounts[@]}" -v "$track/golden:/golden:ro" --entrypoint python3 \
        "$name:python" -m tools.attribution.accuracy --python /output/python-cpu \
        --rust /output/rust-cpu --golden /golden --output /output/accuracy.json
}

cleanup() {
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
    *) printf '用法：bash %s {build|inventory|scan|cpu|cleanup}\n' "$0" >&2; exit 2 ;;
esac
