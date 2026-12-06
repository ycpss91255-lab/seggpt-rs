# Base 管理的 SegGPT Rust 映像

本指南目前僅提供繁體中文。

`docker/.base` 沿用 main 固定的 `v0.43.0-rc9`。本目錄的 Dockerfile 使用 repo 的 Rust crate 和共用原生函式庫打包腳本。本目錄定義唯一的 seggpt-http 映像。 [Rust HTTP 操作說明](../doc/rust-http.md)

## 建置與驗證

在 Linux x86-64、有 Docker Buildx 的環境，從 repo 根目錄執行。

```sh
just build
just test
MODEL_DIR=/path/to/models just run instance 2
```

`just build` 載入 `seggpt-http:local`，`just test` 建置並執行兩個測試階段。`just run` 以 `--ep cpu` 啟動服務，預設從 `models/` 唯讀掛載模型。CUDA 需要 NVIDIA 容器支援，並透過 `SEGGPT_HTTP_EP=cuda` 選擇。

設定 `SEGGPT_HTTP_IMAGE` 可覆寫 `just build` 與 `just run` 的映像標籤。`just run` 的位置參數是模型的 `MODE N` 組合，HTTP 選項僅提供透過 `SEGGPT_HTTP_EP` 選擇的 `--ep`。使用 `--tensorrt-context` 等其他選項時，請直接用 `docker run` 傳入完整的 `seggpt-http` 命令。 [HTTP API 啟動範例](../doc/rust-http.md)

也可透過 base 的 Compose wrapper 建置相同階段。

```sh
cd docker
just docker build --no-prune --target devel-test
just docker build --no-prune --target runtime-test
just docker build --no-prune --target runtime
```

`devel-test` 檢查 base wrapper、Rust 單元測試和 HTTP 命令。`runtime-test` 在實際 runtime 環境檢查非 root 使用者、HTTP 命令和原生函式庫。runtime 的預設命令為 `seggpt-http /models`，port 為 8888。部署時由操作者以唯讀方式將 ONNX 掛載到 `/models`。

`docker/` 的 `runtime` 以非 root 使用者執行，entrypoint 是 base 的 `/usr/local/lib/base/entrypoint.sh`。覆寫預設命令時要傳入完整指令，例如 `seggpt-http --ep cpu /models instance 2`。`seggpt-infer` 與批次量測工具 `seggpt_rs` 由 `just rust-runtime-image` 建置的獨立 CLI 映像提供。 [Rust CLI 映像](../doc/rust-runtime.md)

`setup.toml` 預設關閉 GPU 配額與 GUI，使用 bridge 網路。部署所需的硬體配置由部署環境提供。Jetson 使用 `rust/jetson/` 的獨立 L4T 映像。 [Jetson 指南](../doc/rust-jetson.md)

## ONNX 與 FP32 golden

從 repo 根目錄執行 `just onnx-export-image`，再依匯出文件產生 N=1／N=2 ONNX 與 PyTorch FP32 golden。 [ONNX 匯出與 FP32 golden](../doc/onnx-export.md)
