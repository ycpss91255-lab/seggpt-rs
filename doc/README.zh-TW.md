# seggpt-rs

**[English](../README.md)** | **[繁體中文](README.zh-TW.md)** | **[简体中文](README.zh-CN.md)** | **[日本語](README.ja.md)**

## 架構

SegGPT 使用一組以上的參考影像與遮罩來分割目標影像。將 BAAI SegGPT ViT-Large 權重依模式與參考組數匯出為 ONNX。Rust 執行前後處理，透過 ONNX Runtime（`ort`）使用 CUDA FP32 或預建的 TensorRT EP context。HTTP API 回傳原始遮罩、類別 ID、推論延遲與 GPU arena 記憶體用量。

## 快速開始

Linux x86-64 需要 Docker（含 Buildx）、`just` 和 `curl`。快速開始使用 CPU。將 `SEGGPT_WORKSPACE` 設成包含 clone 的工作區，並備妥 `output/onnx/seggpt_n2.onnx` 和 `data/testset` 下的 hmbb PNG。範例使用兩組參考影像與遮罩。

```bash
export SEGGPT_WORKSPACE=/path/to/workspace
```

若需產生這些檔案，將 `seggpt_vit_large.pth` 放在工作區的 `model/`，並將 `DAVIS-2017-trainval-480p.zip` 放在 `data/davis/`，再從 repo 根目錄執行下列指令。

```bash
just onnx-export-image
just onnx-export "$SEGGPT_WORKSPACE/model" "$SEGGPT_WORKSPACE/output"
just --justfile tools/spike/justfile onnx-build-image
just --justfile tools/spike/justfile onnx-testset
```

[ONNX 匯出與 FP32 golden](onnx-export.md)

建置 x86-64 映像、執行 CPU 測試，再啟動 HTTP 服務。

```bash
just build
just test
MODEL_DIR="$SEGGPT_WORKSPACE/output/onnx" just run instance 2
```

在另一個終端機使用相同的工作區路徑。等 `/healthz` 回傳 `{"status":"ok"}` 後，再送出 hmbb 請求。

```bash
export SEGGPT_WORKSPACE=/path/to/workspace
TESTSET="$SEGGPT_WORKSPACE/data/testset"
curl --fail-with-body --silent --show-error http://127.0.0.1:8888/healthz
curl --fail-with-body --silent --show-error http://127.0.0.1:8888/infer \
    -F "target=@$TESTSET/hmbb_3.png" \
    -F "refs=@$TESTSET/hmbb_1.png" -F "refs=@$TESTSET/hmbb_2.png" \
    -F "masks=@$TESTSET/hmbb_1_mask.png" -F "masks=@$TESTSET/hmbb_2_mask.png" \
    -o http-mask.json
```

回應會寫入 `http-mask.json`。未指定模型組合時，`just run` 預設載入 Instance N=1 模型。HTTP API 文件包含請求欄位、TensorRT EP context 啟動方式和 CLI 逐像素比對。 [HTTP API](rust-http.md)

SegGPT HTTP 映像由 `docker/` 定義。`just run` 預設傳入 `--ep cpu`。設定 `SEGGPT_HTTP_EP=cuda` 啟用 CUDA。在 WSL2 上，`just run` 會偵測 `/dev/dxg`，並唯讀掛載 `/usr/lib/wsl`。其他主機使用 `--gpus all`。可用 `SEGGPT_HTTP_GPU_FLAGS` 覆寫 Docker GPU 參數。 [WSL2 與 TensorRT 設定](rust-http.md#tensorrt-epcontext) · [base Docker 映像指南](../docker/README.md)

## CPU 模式

`seggpt-infer` 和 `seggpt-http` 可用 `--ep cpu` 進行無 GPU 驗收。在 Ryzen 9 5950X 上，使用一組參考圖與遮罩時，純推論每張約需 4.5 秒，不適合部署。執行驗收前，請先準備測試資料及 PyTorch FP32 golden 結果。[CPU 設定與實測](rust-cpu.md)

```bash
just cpu-accept
```

## Jetson AGX Orin

Jetson 使用 `rust/jetson/` 的 L4T 映像，與 `docker/` 的 HTTP 映像各自獨立。在 JetPack 6 aarch64 上，依 Jetson 文件準備 checkout 和模型，再建置 L4T 容器與 Rust 執行檔。CUDA、TensorRT 的執行方式及實機量測見 Jetson 文件與 #11。 [Jetson](rust-jetson.md) · [seggpt-rs #11](https://github.com/ycpss91255-lab/seggpt-rs/issues/11)

```bash
just jetson-image
just jetson-build
```

## 精度與效能

在 RTX 5070 Ti 上，Rust CUDA 與 TensorRT FP32 對 PyTorch FP32 的遮罩像素一致率均有 36/36 案達到 ≥0.999。桌機雙參考 sweep 的端到端中位數為 CUDA 239.03 ms、預建 TensorRT 204.76 ms。Orin 的精度與延遲另見 Jetson 文件。 [桌機量測報告](rust-spike-report.md) · [執行映像量測](rust-runtime.md)

## 授權

Apache-2.0. 見 [LICENSE](../LICENSE).
