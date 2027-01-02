# Jetson（JetPack 7）round-2 共用設定，由同目錄各 stage source。
# 佈局依 #46：<workspace>/{data,output/onnx,cache/{models,engines,contexts,target}}。
cd "$(git -C "$(dirname "${BASH_SOURCE[0]}")" rev-parse --show-toplevel)"
ws=${SEGGPT_JETSON_WORKSPACE:-$HOME/seggpt_rust_ws}
export SEGGPT_ATTRIBUTION_HOST=jetson SEGGPT_JETSON_WORKSPACE=$ws
data=$ws/data
models=$ws/output/onnx
contexts=$ws/cache/contexts
rust=$ws/cache/target-round2/release/seggpt_rs
results=${SEGGPT_ROUND2_RESULTS:-$ws/output/i46-round2}
test -x "$rust"
# 桌機工具以 /contexts/seggpt_nN.onnx 讀 EPContext；engine 依模型所在目錄解析。
# 連結指向容器內 /ws/cache 的絕對路徑（desktop.py 於 TensorRT 格唯讀掛載）。
mkdir -p "$contexts" "$results"
for n in 1 2 4 8; do
    engine=$(readlink "$ws/cache/models/engine_n$n.engine")
    ln -sfn "/ws/cache/models/context_n$n.onnx" "$contexts/seggpt_n$n.onnx"
    ln -sfn "/ws/cache/models/$engine" "$contexts/engine_n$n.engine"
done
sha256sum "$rust" > "$results/rust-binary.sha256"
