# DGX Spark 的 Python＋ORT 與 Rust＋ORT 對照

在 DGX Spark（GB10、aarch64）以同一份 ORT 1.24.0、CUDA 13.0、cuDNN 9.14.0、TensorRT 10.13、ONNX 與 engine，比較兩種語言的推論程序和 HTTP 服務。實驗設計與結果見 [#48](https://github.com/ycpss91255-lab/seggpt-rs/issues/48)。這份資料集獨立於桌機（#31）與 Jetson（#35），不可互相相減或合併。

量測程序沿用 [Jetson 對照](../jetson/README.md) 的 worker 與事件格式，本目錄提供 DGX 的排程、遙測、HTTP 與彙整。

## 量測方式

- 暖機格先跑 5 次不計，再記錄 100 筆，分前處理、session、後處理。冷啟動使用新程序，兩端都先解碼輸入，再建立 session 與執行 `malloc_trim(0)`。
- 每對程序的先後順序依輪次交換，佇列逐輪走完整個矩陣。95% 信賴區間以程序配對差計算。
- 每格開始前等待整機 CPU 忙碌低於 5% 且 GPU 使用率為 0。`nvidia-smi` 與 `/proc` 每 200 ms 取樣一次。
- J/inference 由 `nvidia-smi` 的 `power.draw` 積分，不是整機功耗。
- 不鎖 GPU 時脈，也不清除檔案快取。每格以 `mincore` 記錄模型檔的快取駐留頁數。
- N=8 的 CUDA arena 上限兩端都是 24 GiB，產品預設的 15 GiB 在此平台無法完成推論。

## 執行

將 repo、模型與輸出放在同一個工作區，以 rootless Docker 執行。以下用 `$WS` 表示工作區，repo 在 `$WS/src/repo`。

```sh
docker build -t seggpt-dgx:i48-shared tools/attribution/dgx
run() {
  docker run --rm --network host -v /sys:/sys:ro --device nvidia.com/gpu=all \
    -v "$WS:/ws" -w /ws/src/repo \
    -e SEGGPT_WORKSPACE=/ws -e SEGGPT_TESTSET=/ws/data/testset -e PYTHONPATH=/ws/src/repo \
    -e CARGO_HOME=/ws/cache/cargo -e CARGO_TARGET_DIR=/ws/cache/target seggpt-dgx:i48-shared "$@"
}
run cargo build --manifest-path rust/seggpt_rs/Cargo.toml --locked --release \
  --no-default-features --features jetson --bins
```

在 rootless Docker 使用 host network 時，容器的 `/sys` 是空的，ORT 讀不到 CPU 資訊就會在載入時中止，所以要以唯讀方式掛入主機的 `/sys`。

模型目錄需要 `seggpt_n{1,2,4,8}.onnx`。以下指令建立 N=1 的 engine 與 EPContext，其他 N 以相同方式執行：

```sh
run python3 -m tools.attribution.jetson.context 1 /ws/models/engines/n1 /ws/models \
  --build /ws/models/seggpt_n1.onnx --builder-level 3 --workspace-gib 32
```

HTTP 量測另外需要 `instance_n{1,2}.onnx` 與 `instance_n{1,2}_ctx.onnx`，可用符號連結指向上述檔案。

```sh
BIN=/ws/cache/target/release
run python3 -m tools.attribution.dgx.runner /ws/output/raw /ws/models $BIN/seggpt_rs \
  timing ablation faults audit sustain cpu
run python3 -m tools.attribution.dgx.http_runner /ws/output/raw /ws/models $BIN /ws/data/testset
run python3 -m tools.attribution.dgx.summary /ws/output/raw > summary.json
run python3 -m tools.attribution.dgx.public_data /ws/output/raw /ws/output/public.tar.gz --omit 主機名稱
```

中斷後以相同指令續跑，已完成的格會略過，失敗的格會保留為 `.attempt-N`。

## 測試

```sh
PYTHONPATH=. python3 -m unittest discover -s tools/attribution/dgx/tests
```

前處理等價測試需要 NumPy 與 OpenCV，在量測容器內執行。
