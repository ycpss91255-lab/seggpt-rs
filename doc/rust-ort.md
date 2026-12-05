# SegGPT Rust ORT 推論

#36 的推論入口使用單一二值遮罩與單一輸出遮罩。多 class、`class_id` 及忽略類別 `-1` 由 #39 處理。

在 repo 根目錄執行下列指令。recipe 從自身所在目錄向上尋找有 `data/testset` 的 workspace。可用 `SEGGPT_WORKSPACE` 指定包含 checkout、資料與快取的 workspace。合併後從一般 checkout 執行相同指令。

```sh
just -f rust/justfile test
just -f rust/justfile test-gpu
just -f rust/justfile build
just -f rust/justfile dump
just -f rust/justfile run cuda
just -f rust/justfile run cuda-tf32
just -f rust/justfile sweep cuda
just -f rust/justfile compare
```

`test` 除了內附 golden，還需要 #35 產生的 `data/testset/cases.json` 與影像檔（35 個 DAVIS 案例及 hmbb）。`test-gpu` 和 `test-tensorrt` 還需要 `output/onnx/seggpt_n1.onnx`、可用的 GPU 及對應的 ORT 函式庫。兩條 GPU recipe 已帶 `cargo test -- --ignored`。只跑指定案例時可用 `just -f rust/justfile run cuda --case bike-packing-n1`。

固定使用 `seggpt-rust-spike:local`。Image 的預設 Rust 為 1.91.1，`ort` 需要 1.92。首次執行 Cargo 需要連網下載釘版 Rust 1.92.0 與未快取依賴。工具鏈存於 `.cache/rustup`，ORT 動態函式庫由 `rust/ort-env.sh` 載入。工作區共用 justfile 的舊 `rust-build`、`rust-run`、`compare`、`bench` 與 `all` 已改用 `legacy-` 前綴。

TensorRT EP 需要 `libnvinfer.so.10`。已驗證 CUDA 13 的 TensorRT 10.16.1.11 可從 [NVIDIA 套件索引](https://pypi.nvidia.com/tensorrt-cu13-libs/) 安裝。安裝指令由 workspace 根目錄執行，後續推論指令由 repo 根目錄執行。套件與 engine 分別存入 `.cache/trt10` 與 `.cache/trt`。

```sh
docker run --rm -v "$PWD:/ws" --device /dev/dxg -v /usr/lib/wsl:/usr/lib/wsl:ro \
  seggpt-rust-spike:local env TMPDIR=/ws/.cache /opt/ort/bin/python -m pip install \
  --index-url https://pypi.nvidia.com --only-binary=:all: --no-deps --no-cache-dir \
  --target /ws/.cache/trt10 'tensorrt-cu13-libs==10.16.1.11'
```

```sh
export SEGGPT_TRT10_LIB_DIR=/ws/.cache/trt10/tensorrt_libs
just -f rust/justfile test-tensorrt
just -f rust/justfile run tensorrt
just -f rust/justfile sweep tensorrt
```

`test-tensorrt` 讀取 ORT profile，確認至少一個節點實際在 TensorRT 執行。若要記錄各 provider 的執行分布，可單獨執行下方指令。將 N 換成 1、2、4、8 各跑一次。正式延遲則使用已建好的 engine，並關閉 profiling。

```sh
ORT_LOG=info SEGGPT_ORT_PROFILE_PREFIX=/ws/output/rust-tensorrt/ort \
  just -f rust/justfile run tensorrt --sweep --n 4 --output /ws/.cache/trt-probe
```

原始 image 缺少 TensorRT 10 時，ORT 回傳以下錯誤，後續已用 NVIDIA 官方 wheel 驗證通過。下載來源以已驗證的 NVIDIA 索引為準。

```text
/onnxruntime_src/onnxruntime/core/session/provider_bridge_ort.cc:2043 onnxruntime::Provider& onnxruntime::ProviderLibrary::Get() [ONNXRuntimeError] : 1 : FAIL : Failed to load library /opt/ort/lib/python3.11/site-packages/onnxruntime/capi/libonnxruntime_providers_tensorrt.so with error: libnvinfer.so.10: cannot open shared object file: No such file or directory
```

從 #35 取得 `data/testset`、`output/onnx/seggpt_n{1,2,4,8}.onnx`、`output/torch-fp32`、`output/torch-tf32` 以及現有的 `output/ort-py`。可用 `just -f rust/justfile sweep cuda 4` 單獨量測 N=4，並將日誌保存為 `sweep-n4.log`。TensorRT 若發生錯誤，保留 `output/rust-tensorrt/run.log` 或對應的 sweep 日誌。

交錯量測在 GPU 閒置且 TensorRT engine 已建好時執行。若要開始新的量測，先移走既有的 `output/rust-interleaved`。若同一批次被中斷，可用 `SEGGPT_BENCH_RESUME=1` 接續，已完成 36 個案例和四組 sweep 的變體會保留。

```sh
export SEGGPT_TRT10_LIB_DIR=/ws/.cache/trt10/tensorrt_libs
just -f rust/justfile bench
SEGGPT_BENCH_ROUNDS=/ws/output/rust-interleaved just -f rust/justfile compare
```

每輪執行 Rust CUDA、Rust CUDA TF32、Rust TensorRT，起點逐輪移動一個位置。每個案例、每輪暖機 3 次並保留 10 筆樣本。各表採相同 N 的所有樣本，分別報中位數、p10 和 p90。Rust 禁止 CPU EP fallback。

- Rust `session.run` 從 tensor view 建立後開始至同步呼叫返回。端到端從已解碼影像開始，包含前處理、tensor view、推論與後處理。
- Python ORT `session.run` 包含同步呼叫及其結果。端到端從已解碼影像開始，包含 NumPy 前處理、推論與後處理。
- Torch 端到端量測既有 `SegGPTBackend.infer()`，並由 #35 工具另存 `prompt()` 的同步壁鐘時間。其 `prompt()` 範圍含 prompt 前處理與相關後處理。

各方法的端到端計時皆排除 PNG 解碼、輸出寫檔、模型與 session 載入。TensorRT 的冷 engine 建置另行記錄。正式推論輸出二值 PNG、little-endian raw f32 與延遲樣本。

CUDA 的 N=4、8 sweep 與 #35 的 Python ORT 採用相同的配置，使用 `kSameAsRequested` arena 及 cuDNN heuristic 搜尋。N=8 另將 CUDA arena 上限設為 15 GiB，並關閉 cuDNN 最大 workspace。

前處理 dump 使用以列優先排列的 RGB 與單通道二值 uint8，以及 little-endian NCHW f32。`dump` 將所有案例寫到 `output/rust-preproc/`。`run` 會將 dump 與推論結果放在一起。摘要寫到 `output/rust-compare/summary.json` 及 `summary.md`。
