# Rust CPU 推論

使用 `--ep cpu` 在沒有 GPU 裝置的環境執行推論，或重現與 PyTorch FP32 golden 的比對。CLI 與 HTTP 服務讀取一般 FP32 ONNX 模型。Instance 模型優先使用 `instance_nN.onnx`，缺檔時使用 `seggpt_nN.onnx`，Semantic 使用 `semantic_nN.onnx`。CPU 推論使用主機記憶體，HTTP 回傳的 `gpu_mem_mb` 為 0。預建 TensorRT context 需要 GPU，與 `--ep cpu` 互斥。

`docker/` 的 HTTP 映像與 `rust/Dockerfile` 的 CLI 映像動態載入 ONNX Runtime GPU 1.31.1 的 `libonnxruntime.so`。CPU 路徑直接用 ORT 內建的 CPU EP，無需註冊 CUDA 或 TensorRT，也無需把 GPU 裝置或驅動程式掛進容器。部署延遲取決於 CPU、prompt 數及可用的記憶體。

另以空的 tmpfs 覆蓋容器的 `/opt/seggpt/cuda` 與 `/opt/seggpt/trt`，將動態庫搜尋路徑限於 `/opt/seggpt/ort`。`--ep cpu` 仍可輸出 PNG。以同一環境執行 `--ep cuda` 時，ORT 在載入 CUDA EP 時回報 `libcublasLt.so.13: cannot open shared object file`。

## CLI 與 HTTP

讓 `MODEL_DIR` 指向含有 N=2 Instance ONNX 的目錄，`TESTSET` 指向下列 hmbb PNG 所在目錄，`OUTPUT` 指向可寫的輸出目錄。

```bash
just build
just rust-runtime-image

docker run --rm --network none \
  -v "$MODEL_DIR:/models:ro" -v "$TESTSET:/case:ro" -v "$OUTPUT:/output" \
  seggpt-i40-runtime:local --ep cpu /models /case/hmbb_3.png /output/cpu-mask.png \
  /case/hmbb_1.png /case/hmbb_1_mask.png /case/hmbb_2.png /case/hmbb_2_mask.png

docker run -d --rm --name seggpt-http-cpu -p 127.0.0.1:8888:8888 \
  -v "$MODEL_DIR:/models:ro" seggpt-http:local seggpt-http --ep cpu /models instance 2

# 模型載入完成後，健康檢查會回應 HTTP 200。
curl --fail http://127.0.0.1:8888/healthz
curl --fail http://127.0.0.1:8888/infer \
  -F "target=@$TESTSET/hmbb_3.png" \
  -F "refs=@$TESTSET/hmbb_1.png" -F "masks=@$TESTSET/hmbb_1_mask.png" \
  -F "refs=@$TESTSET/hmbb_2.png" -F "masks=@$TESTSET/hmbb_2_mask.png" \
  -o "$OUTPUT/http-cpu-mask.json"
docker stop seggpt-http-cpu
```

HTTP 回傳的 mask 格式見 [Rust HTTP API](rust-http.md)。

## Session 記憶體

CPU EP 為每個載入的模型保留一份權重和 ORT CPU arena。桌機實測包含權重、arena 與其他配置的峰值 RSS，單載 N1 約 4.24 GB，單載 N2 約 7.02 GB，同時載入約 11.22 GB。

可設定 `SEGGPT_MEMORY_EXPERIMENT=no-cpu-arena` 關閉 CPU arena。這個變數一次選擇一種記憶體策略。直接啟動容器時可加上 `-e SEGGPT_MEMORY_EXPERIMENT=no-cpu-arena`，或從 repo 根目錄執行以下命令。

```bash
SEGGPT_MEMORY_EXPERIMENT=no-cpu-arena MODEL_DIR="$MODEL_DIR" just run instance 2
```

## CPU 驗收

工作區需含 [#35 驗收資料](rust-ort.md)中的 `data/testset`、`output/onnx/seggpt_n{1,2}.onnx` 與 `output/torch-fp32`，並備妥含 Python 比對工具依賴的 `seggpt-rust-spike:local` 映像。CUDA FP32 欄位使用已有的 `output/rust-cuda` 結果。若要重建這一欄，先在有 GPU 的環境執行 `just --justfile rust/justfile run cuda`。沒有 CUDA 結果時，報告會列出缺少的項目，CPU 驗收仍可獨立執行。

```bash
export SEGGPT_WORKSPACE=/path/to/workspace
just --justfile rust/justfile cpu-accept

# 只執行指定案例，報告會寫到對應的案例子目錄。
just --justfile rust/justfile cpu-accept bike-packing-n1
just --justfile rust/justfile cpu-accept hmbb
```

Recipe 建置既有 runtime，執行 `seggpt_rs --ep cpu` 產出 `output/rust-cpu`，再用既有比對工具輸出 `output/rust-cpu-compare/summary.md` 及逐案例的 `summary.json`。報告涵蓋遮罩像素一致率（門檻 0.999）、對 FP32 與 GT 的 IoU、raw prediction 誤差、前處理差異像素和延遲。每個案例暖機 3 次、量測 10 次。端到端包含前處理、推論與後處理，不含檔案 I/O 與 session 初始化。

`bash rust/tests/cpu-accept.sh` 使用假 Docker 驗證 recipe 的參數、案例選擇及推論失敗時的中止行為。請在已安裝 just 的主機執行。

## 實測延遲

AMD Ryzen 9 5950X（16 核心、32 執行緒）、WSL2、ORT 1.31.1。CPU 使用 ORT 預設執行緒設定，在 `--network none` 且無 GPU 裝置的容器執行。量測期間未另外啟動 CPU 負載容器。資料涵蓋 35 個 DAVIS 案例與 1 個 hmbb，各案例暖機 3 次後量測 10 次。CUDA FP32 欄位沿用已有的 CUDA 基準。各 N 使用該組全部樣本統計，延遲單位為秒，依序列出中位數（p10–p90）。

| N | EP | 案例數 | 純推論 | 端到端 |
| ---: | --- | ---: | ---: | ---: |
| 1 | CPU | 30 | 4.499（4.200–4.972） | 4.511（4.212–4.984） |
| 1 | CUDA FP32 | 30 | 0.115（0.111–0.124） | 0.122（0.118–0.132） |
| 2 | CPU | 6 | 9.118（8.786–9.539） | 9.134（8.806–9.556） |
| 2 | CUDA FP32 | 6 | 0.247（0.229–0.336） | 0.258（0.239–0.350） |

CPU 有 36/36 個案例達到 PyTorch FP32 golden 的遮罩像素一致率門檻 0.999。hmbb 對 GT 的 IoU 為 0.9383830455259027。
