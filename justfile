set shell := ["bash", "-euo", "pipefail", "-c"]

tools := "tools/deploy_quant"
http_image := "seggpt-http:local"
onnx_export_image := "seggpt-onnx-export:local"

build *flags:
    docker build -t {{http_image}} rust {{flags}}

[positional-arguments]
run *models:
    model_dir=$(realpath -e -- "${MODEL_DIR:-models}"); \
        docker run --rm --gpus all -p 127.0.0.1:8888:8888 \
            --mount "type=bind,src=$model_dir,dst=/models,readonly" {{http_image}} /models "$@"

test: rust-runtime-test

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
    workspace=$(bash {{tools}}/workspace.sh);         docker run --rm --network none -e PYTHONDONTWRITEBYTECODE=1         -v "$workspace:/ws" -w "/ws/$(realpath --relative-to="$workspace" .)"         seggpt-rust-spike:local python {{tools}}/load_check.py

deploy-quant-runtime samples="3":
    PYTHONDONTWRITEBYTECODE=1 python3 {{tools}}/runtime.py --samples "{{samples}}"

deploy-quant-runtime-slim samples="3":
    PYTHONDONTWRITEBYTECODE=1 python3 {{tools}}/runtime.py --samples "{{samples}}" --modes python-slim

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

rust-memory-python-ort-pair samples="3":
    PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=tools/deploy_quant \
        python3 tools/rust_memory/baseline.py --python-ort-pair --samples "{{samples}}"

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
