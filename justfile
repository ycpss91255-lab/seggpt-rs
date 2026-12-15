set shell := ["bash", "-euo", "pipefail", "-c"]

tools := "tools/deploy_quant"
http_image := env_var_or_default("SEGGPT_HTTP_IMAGE", "seggpt-http:local")
http_build_context := "--build-context rust_src=./rust"
onnx_export_image := "seggpt-onnx-export:local"

[positional-arguments]
build *flags:
    docker buildx build --load --target runtime -t "{{http_image}}" {{http_build_context}} "$@" docker

[positional-arguments]
run *models:
    model_dir=$(realpath -e -- "${MODEL_DIR:-models}"); \
        gpu=(); ep=cpu; \
        case "${SEGGPT_HTTP_EP:-cpu}" in \
            cpu) ;; \
            cuda) ep=cuda; gpu=(--gpus all) ;; \
            *) echo "SEGGPT_HTTP_EP 必須是 cpu 或 cuda" >&2; exit 2 ;; \
        esac; \
        docker run --rm "${gpu[@]}" -p 127.0.0.1:8888:8888 \
            --mount "type=bind,src=$model_dir,dst=/models,readonly" "{{http_image}}" \
            seggpt-http --ep "$ep" /models "$@"

[positional-arguments]
test *flags:
    docker buildx build --target devel-test --output type=cacheonly {{http_build_context}} "$@" docker
    docker buildx build --target runtime-test --output type=cacheonly {{http_build_context}} "$@" docker

e2e:
    image="${SEGGPT_HTTP_IMAGE:-seggpt-http:e2e42}"; \
        SEGGPT_HTTP_IMAGE="$image" just build; \
        cid=$(docker run --rm -d --network none \
            --mount "type=bind,src=$PWD/rust/seggpt_rs/tests/fixtures/synthetic,dst=/models,readonly" \
            "$image" seggpt-http --ep cpu /models); \
        trap 'docker stop "$cid" >/dev/null' EXIT; \
        docker run --rm --network "container:$cid" -v "$PWD:/w:ro" -w /w \
            python:3.11-slim@sha256:7032841967d07aa3353905945dc186901c89b6b319c61425f4439f677a4a8a34 \
            python test/e2e/check.py http://127.0.0.1:8888 example

generate-synthetic:
    docker run --rm --user "$(id -u):$(id -g)" -v "$PWD:/w" -w /w \
        --tmpfs /build:exec,mode=1777 -e TMPDIR=/build -e PYTHONPATH=/build/packages \
        python:3.11-slim@sha256:7032841967d07aa3353905945dc186901c89b6b319c61425f4439f677a4a8a34 \
        sh -ec 'pip install --no-cache-dir --target /build/packages onnx==1.19.1 && python tools/onnx_export/generate_synthetic.py'

onnx-export-image:
    nice -n 10 docker build -t {{onnx_export_image}} tools/onnx_export

[positional-arguments]
onnx-export model_dir output_dir:
    model_dir=$(realpath -e -- "$1"); mkdir -p -- "$2"; output_dir=$(realpath -e -- "$2"); \
        nice -n 10 docker run --cpus=4 --rm --network none \
            --mount "type=bind,src=$model_dir,dst=/checkpoint,readonly" \
            --mount "type=bind,src=$PWD/model,dst=/checkpoint-config,readonly" \
            --mount "type=bind,src=$output_dir,dst=/output" \
            {{onnx_export_image}} export_onnx.py --n 1; \
        nice -n 10 docker run --cpus=4 --rm --network none \
            --mount "type=bind,src=$model_dir,dst=/checkpoint,readonly" \
            --mount "type=bind,src=$PWD/model,dst=/checkpoint-config,readonly" \
            --mount "type=bind,src=$output_dir,dst=/output" \
            {{onnx_export_image}} export_onnx.py --n 2

[positional-arguments]
torch-golden model_dir testset_dir output_dir:
    model_dir=$(realpath -e -- "$1"); testset_dir=$(realpath -e -- "$2"); \
        mkdir -p -- "$3"; output_dir=$(realpath -e -- "$3"); \
        nice -n 10 docker run --cpus=4 --rm --network none \
            --mount "type=bind,src=$model_dir,dst=/checkpoint,readonly" \
            --mount "type=bind,src=$PWD/model,dst=/checkpoint-config,readonly" \
            --mount "type=bind,src=$testset_dir,dst=/testset,readonly" \
            --mount "type=bind,src=$output_dir,dst=/output" \
            {{onnx_export_image}} torch_ref.py

# 不掛載 GPU，以 PyTorch FP32 golden 驗收 CPU 推論。
[positional-arguments]
cpu-accept *args:
    just --justfile rust/justfile cpu-accept "$@"

deploy-quant-test:
    PYTHONDONTWRITEBYTECODE=1 PYTHONPATH={{tools}} python3 -m unittest discover -s {{tools}}/tests

deploy-quant-build-rust:
    bash {{tools}}/build-rust.sh

deploy-quant-image implementation:
    bash {{tools}}/build-image.sh "{{implementation}}"

deploy-quant-inventory:
    bash {{tools}}/inventory.sh

deploy-quant-audit:
    bash {{tools}}/audit.sh

deploy-quant-load:
    workspace=$(bash {{tools}}/workspace.sh); \
        mkdir -p "$workspace/output/i44"; \
        nice -n 10 docker run --cpus=4 --rm --network none -v "$workspace:/ws" \
            -w "/ws/$(realpath --relative-to="$workspace" .)" {{onnx_export_image}} {{tools}}/load_check.py

deploy-quant-runtime samples="3":
    PYTHONDONTWRITEBYTECODE=1 python3 {{tools}}/runtime.py --samples "{{samples}}"

deploy-quant-report:
    workspace=$(bash {{tools}}/workspace.sh); \
        PYTHONDONTWRITEBYTECODE=1 python3 {{tools}}/summarize.py "$workspace/output/i44"; \
        python3 {{tools}}/report.py < "$workspace/output/i44/rows.json" \
        > "$workspace/output/i44/summary.md"

# 傳入 --no-cache 可重建所有映像層。
rust-runtime-image *flags:
    docker build {{flags}} --target runtime -t seggpt-i40-runtime:local rust
    bash rust/runtime-check.sh

rust-runtime-test *flags:
    docker build {{flags}} --target test -t seggpt-i40-test:local rust
    docker run --rm --network none seggpt-i40-test:local

rust-runtime-smoke $model_dir:
    docker build --target smoke-tools -t seggpt-i40-smoke:local rust
    bash rust/runtime-gpu.sh "$model_dir"

rust-memory-baseline samples="3":
    PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=tools/deploy_quant python3 tools/rust_memory/baseline.py --samples "{{samples}}"

rust-memory-summary:
    workspace=$(bash {{tools}}/workspace.sh); \
        PYTHONDONTWRITEBYTECODE=1 python3 tools/rust_memory/summarize.py "$workspace/output/i54/baseline.json"

rust-memory-build:
    bash tools/rust_memory/build.sh

rust-memory-experiment name *options:
    PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=tools/deploy_quant python3 tools/rust_memory/experiment.py "{{name}}" {{options}}

rust-memory-verify name:
    workspace=$(bash {{tools}}/workspace.sh); \
        checkout="/ws/$(realpath --relative-to="$workspace" .)"; \
        docker run --rm --network none -v "$workspace:/ws" \
            -e PYTHONDONTWRITEBYTECODE=1 -e SEGGPT_WORKSPACE=/ws \
            -e "PYTHONPATH=$checkout/tools/onnx_export" \
            seggpt-rust-spike:local python "$checkout/tools/rust_memory/verify.py" "/ws/output/i54/{{name}}"

rust-memory-prebuild:
    bash tools/rust_memory/prebuild.sh

rust-memory-image target:
    docker build --target "{{target}}" -t "seggpt-i54-{{target}}:local" tools/rust_memory/docker

rust-memory-deployment *options:
    PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=tools/deploy_quant python3 tools/rust_memory/deployment.py {{options}}

rust-memory-experiment-summary:
    workspace=$(bash {{tools}}/workspace.sh); \
        PYTHONDONTWRITEBYTECODE=1 python3 tools/rust_memory/summarize.py "$workspace/output/i54" --experiments

rust-memory-scan label image:
    bash tools/rust_memory/scan.sh "{{label}}" "{{image}}"

jetson_workspace := env_var_or_default("SEGGPT_JETSON_WORKSPACE", env_var("HOME") + "/seggpt_rust_ws")
jetson_image := "seggpt-jetson:i11"
jetson_docker := 'docker run --rm --runtime nvidia -v "' + jetson_workspace + ':/ws"'
jetson_binary := "/ws/cache/jetson-target/release/seggpt_rs"

jetson-image:
    docker build --network host --platform linux/arm64 -t {{jetson_image}} rust/jetson

jetson-build:
    workspace="{{jetson_workspace}}"; checkout=$(realpath --relative-to="$workspace" "$PWD"); \
        [[ "$checkout" != .. && "$checkout" != ../* ]] || { echo "請在 Jetson 工作區內執行" >&2; exit 1; }; \
        mkdir -p "$workspace/cache/jetson-cargo"; \
        {{jetson_docker}} --network host -w "/ws/$checkout/rust/seggpt_rs" \
            -e CARGO_HOME=/ws/cache/jetson-cargo -e CARGO_TARGET_DIR=/ws/cache/jetson-target \
            {{jetson_image}} cargo build --locked --release --no-default-features --features jetson

_jetson-models:
    mkdir -p "{{jetson_workspace}}/cache/jetson-models" "{{jetson_workspace}}/cache/jetson-trt"
    for n in 1 2; do \
        test -s "{{jetson_workspace}}/models/instance_n$n.onnx"; \
        ln -sfn "../../models/instance_n$n.onnx" "{{jetson_workspace}}/cache/jetson-models/seggpt_n$n.onnx"; \
    done

jetson-run ep *args: _jetson-models
    {{jetson_docker}} --network none -e SEGGPT_ORT_PROFILE_PREFIX {{jetson_image}} {{jetson_binary}} \
        --ep "{{ep}}" --model-dir /ws/cache/jetson-models --engine-cache /ws/cache/jetson-trt {{args}}

jetson-summary ep:
    workspace="{{jetson_workspace}}"; checkout=$(realpath --relative-to="$workspace" "$PWD"); \
        [[ "$checkout" != .. && "$checkout" != ../* ]] || { echo "請在 Jetson 工作區內執行" >&2; exit 1; }; \
        {{jetson_docker}} --network none {{jetson_image}} python3 "/ws/$checkout/rust/jetson/summary.py" \
            /ws/data/testset/cases.json /ws/data/torch-fp32 "/ws/output/rust-{{ep}}"

jetson-measure ep case cache="jetson-trt": _jetson-models
    workspace="{{jetson_workspace}}"; checkout=$(realpath --relative-to="$workspace" "$PWD"); \
        [[ "$checkout" != .. && "$checkout" != ../* ]] || { echo "請在 Jetson 工作區內執行" >&2; exit 1; }; \
        [[ "{{cache}}" =~ ^[a-zA-Z0-9_-]+$ ]] || { echo "請指定單一快取目錄名稱" >&2; exit 1; }; \
        {{jetson_docker}} --network host -e CARGO_HOME=/ws/cache/jetson-cargo \
            -e CARGO_TARGET_DIR=/ws/cache/jetson-measure-target {{jetson_image}} bash -euc 'checkout="$1"; source=/ws/cache/jetson-measure-source; \
                mkdir -p "$source"; cp -r "$checkout/rust/seggpt_rs/"{Cargo.toml,Cargo.lock,rust-toolchain.toml,src} "$source/"; \
                cp "$checkout/tools/rust_memory/worker.rs" "$source/src/bin/rust_memory.rs"; \
                cd "$source"; cargo build --locked --release --no-default-features --features jetson --bin rust_memory' \
            bash "/ws/$checkout"; \
        {{jetson_docker}} --network none -e "PYTHONPATH=/ws/$checkout/tools/deploy_quant" \
            {{jetson_image}} python3 "/ws/$checkout/rust/jetson/measure_run.py" \
            /ws/cache/jetson-measure-target/release/rust_memory "{{ep}}" "{{case}}" \
            /ws/cache/jetson-models "/ws/cache/{{cache}}"
