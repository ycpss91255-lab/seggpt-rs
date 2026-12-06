# Rust 執行映像

HTTP 服務使用 base 管理的 `docker/` 映像。從 repo 根目錄執行 `just build`、`just test` 和 `just run`。以下 `rust/Dockerfile` 的 recipes 用於 CLI、獨立的 Rust CPU 測試與歷史量測。 [HTTP 映像指南](../docker/README.md)

`rust/Dockerfile` 使用 Rust 1.92.0 編譯 CLI，並將 ONNX Runtime GPU 1.31.1、CUDA 13、cuDNN 9 與 TensorRT 10.16 的動態程式庫放入 Ubuntu 24.04 執行階段。使用 `seggpt-infer` 執行 `SegGpt::infer` 的 CUDA FP32 instance 推論。既有的 `seggpt_rs` 也在映像內，可用 `--entrypoint seggpt_rs` 選擇其 TensorRT 執行模式。

模型與 engine 由呼叫端在執行期掛載。CLI 以 PNG 讀取目標圖、參考圖及參考遮罩，並輸出單通道 PNG。每組 prompt 指定一張參考圖與遮罩，模型目錄須含對應 prompt 數量的 `instance_nN.onnx`。

在無 GPU 的部署或驗收環境，可在 `MODEL_DIR` 前加 `--ep cpu`。操作方式與量測見 [Rust CPU 推論](rust-cpu.md)。

Linux glibc 上，`seggpt-infer` 在載入 session 後預設呼叫 `malloc_trim(0)`。若要比較原配置，可設定 `SEGGPT_MEMORY_EXPERIMENT=baseline`。

同一份 Dockerfile 可用 `--build-arg TRT_BUILDER_RESOURCES=prebuilt` 建置只保留 TensorRT 推論所需函式庫的映像。啟動時在 `MODEL_DIR` 前加 `--tensorrt-context`。目錄須含對應的 `instance_nN_ctx.onnx`，以及 context 以相對路徑參照的引擎。部署 GPU 架構與 TensorRT 版本須符合預建環境。預建與量測步驟見 [Rust 記憶體報告](rust-memory.md)。

```bash
export SEGGPT_WORKSPACE=/path/to/workspace
just rust-runtime-image --no-cache
just rust-runtime-test --no-cache

# 工作區需含本 checkout 與 model/seggpt_vit_large.pth。
# 已有 instance_n2.onnx 時，直接將其所在目錄傳給冒煙測試。
just --justfile tools/spike/justfile onnx-build-image
just --justfile rust/justfile api-model instance 2
just rust-runtime-smoke "$SEGGPT_WORKSPACE/output/i39/models"
```

```bash
docker run --rm seggpt-i40-runtime:local --help
docker run --rm --network none --device /dev/dxg -v /usr/lib/wsl:/usr/lib/wsl:ro \
  -v "$SEGGPT_WORKSPACE:/ws" seggpt-i40-runtime:local \
  /ws/output/i39/models /ws/target.png /ws/output/mask.png \
  /ws/ref1.png /ws/ref1_mask.png /ws/ref2.png /ws/ref2_mask.png
```

`rust-runtime-test` 建置 `rust/Dockerfile` 的 `test` 階段。CPU 測試容器關閉網路，並使用 repo 內的 golden fixture。額外需要 DAVIS 與 OpenCV 的前處理比對仍可用 `just --justfile rust/justfile test` 執行。GPU 冒煙測試使用 repo 內的 hmbb 圖片及預期遮罩，確認輸出遮罩的尺寸、PNG 格式及二值像素後，計算前景 IoU 與像素一致率。通過門檻為 mIoU > 0.9。

## 本機快取與驗證範圍

本次建置重用的 native 程式庫及量測暫存放在 `/home/cyc/seggpt_ws/.cache/`。Dockerfile 步驟產生的映像層快取由 rootless Docker 的 BuildKit 管理。使用 `--no-cache` 會重新執行建置步驟。

Rust aarch64／Jetson 映像需實機驗證。建置時間、映像大小與推論效能待實測後再記錄。見 [#41](https://github.com/ycpss91255-lab/seggpt/issues/41)。

## 驗收紀錄

- `just rust-runtime-test --no-cache` 重建 CPU 測試映像，並在無網路、未掛載工作區的容器中通過 24 項測試。另有 5 項需外部資料或 GPU 的測試由本地 recipe 執行。
- 本地 DAVIS／hmbb 的 36 個案例在 Rust 與 OpenCV／NumPy 之間逐位元一致。
- 本機 WSL2／RTX 5070 Ti（測前 `nvidia-smi` 顯示利用率 0%，無執行中的程序）。指定 `--build-context native=<本機程式庫目錄>`，重用已取得的 ORT 1.31.1、CUDA 13、cuDNN 9.28.1.4 和 TensorRT 10.16.1.11。無快取建置與 CLI `--help` 檢查共 **245.93 秒**，未計入準備程式庫目錄的時間。Docker 回報映像大小 **12,404,804,901 bytes（12.4 GB）**。
- 上述 runtime 的 CUDA FP32 hmbb（兩組 prompt）通過，**mIoU 0.938383046**、像素一致率 **0.998878571**。第一次 `SegGpt::infer` 耗時 **10,367.875 ms**，包含模型及 session 初始化。
- 在同一映像使用既有 TensorRT 10 engine 執行 DAVIS `bike-packing-n1`。ORT profile 確認有 `TensorrtExecutionProvider` 節點。暖機 3 次後，10 次 session 延遲中位數 **92.39 ms**，前處理、推論與後處理合計中位數 **100.96 ms**。
- 從網路取得套件的無快取 runtime 建置成功，耗時 **3,779.56 秒**（約 63 分鐘，主要耗在下載）。Docker 回報 **12,317,487,345 bytes（12.32 GB）**。使用 cuDNN 9.29.0.40 的該映像，hmbb mIoU 仍為 **0.938383046**，像素一致率 **0.998878571**，第一次推論含初始化為 **10,332.233 ms**。
- 網路建置的映像也確認有 TensorRT EP 節點。使用同一個既有 engine，10 次 session 延遲中位數為 **92.739 ms**，端到端中位數為 **101.478 ms**。
