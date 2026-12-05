# ONNX 匯出與 FP32 golden

從 repo 根目錄執行。將 BAAI SegGPT ViT-Large 的 `seggpt_vit_large.pth` 放在 `$SEGGPT_WORKSPACE/model/`。匯出映像使用 CPU PyTorch 2.7.1 與 ONNX opset 17。模型設定來自 checkout 的 `model/seggpt_vit_large.yaml`。

```bash
export SEGGPT_WORKSPACE=/path/to/workspace
just onnx-export-image
just onnx-export "$SEGGPT_WORKSPACE/model" "$SEGGPT_WORKSPACE/output/rebuilt"
```

產物是 `output/rebuilt/onnx/seggpt_n1.onnx` 和 `seggpt_n2.onnx`，每份約 1.4 GiB。每份圖固定 instance 模式與 prompt 數量。匯出完成後才發布對應檔案。Rust HTTP API 按 `instance_n1.onnx`、`instance_n2.onnx` 的檔名載入，可用 `just -f rust/justfile api-model instance 2` 直接產生 `output/i39/models/instance_n2.onnx`。

FP32 golden 使用 `data/testset/cases.json` 與它引用的 PNG。需要重建測試集時，先將 `DAVIS-2017-trainval-480p.zip` 放到 `data/davis/`，再執行以下兩個 `tools/spike` recipes。

```bash
just -f tools/spike/justfile onnx-build-image
just -f tools/spike/justfile onnx-testset
just torch-golden "$SEGGPT_WORKSPACE/model" "$SEGGPT_WORKSPACE/data/testset" "$SEGGPT_WORKSPACE/output/rebuilt"
```

上述指令將 golden 存在 `output/rebuilt/torch-fp32/<case-id>/`。每案包含二值 `mask.png`、小端序 `pred.f32`（形狀 `1 × 3 × 448 × 448`）與 `latency.json`。延遲欄位記錄單次 CPU 計算時間。Jetson 比對使用相同檔案，放在該工作區的 `data/torch-fp32/`。

`tools/rust_compare/compare.py` 固定讀取 `$SEGGPT_WORKSPACE/output/torch-fp32`。若要讓比對工具使用新 golden，請先備份該目錄中的既有 golden，再以 `output` 作為 `torch-golden` 的輸出根目錄。這會覆寫既有案例的同名檔案。

```bash
just torch-golden "$SEGGPT_WORKSPACE/model" "$SEGGPT_WORKSPACE/data/testset" "$SEGGPT_WORKSPACE/output"
just -f rust/justfile compare
```

重建與既有圖的雜湊可用 `sha256sum "$SEGGPT_WORKSPACE"/output/{onnx,rebuilt/onnx}/seggpt_n{1,2}.onnx` 比對。Rust 的遮罩一致率、原始預測差與 hmbb 回歸指標由 `tools/rust_compare/compare.py` 產生。 [Rust ORT 驗收](rust-ort.md)
