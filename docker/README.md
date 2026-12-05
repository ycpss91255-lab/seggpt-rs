# Base 管理的 SegGPT Rust 映像

`docker/.base` 沿用 main 固定的 `v0.43.0-rc9`。本目錄的 Dockerfile 使用 repo 的 Rust crate 和共用原生函式庫打包腳本。根目錄的 `just build` 仍走 `rust/Dockerfile`。 [Rust HTTP 操作說明](../doc/rust-http.md)

## 建置與驗證

在有權使用 Docker 的建置環境，從 repo 根目錄執行以下指令。

```sh
cd docker
just docker build --no-prune --target devel-test
just docker build --no-prune --target runtime-test
just docker build --no-prune --target runtime
```

`devel-test` 檢查 base wrapper、Rust 單元測試和 HTTP 命令。`runtime-test` 在實際 runtime 環境檢查非 root 使用者、HTTP 命令和原生函式庫。runtime 的預設命令為 `seggpt-http /models`，port 為 8888。部署時由操作者以唯讀方式將 ONNX 掛載到 `/models`。

`setup.toml` 預設關閉 GPU 配額與 GUI，使用 bridge 網路。部署所需的硬體配置由部署環境提供。Jetson 使用獨立流程。 [Jetson 指南](../doc/rust-jetson.md)

## ONNX 與 FP32 golden

從 repo 根目錄執行 `just onnx-export-image`，再依匯出文件產生 N=1／N=2 ONNX 與 PyTorch FP32 golden。 [ONNX 匯出與 FP32 golden](../doc/onnx-export.md)
