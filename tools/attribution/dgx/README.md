# DGX Spark 的 Python＋ORT 與 Rust＋ORT 對照

在 DGX Spark（GB10、aarch64）以同一份 ORT 1.24.0、CUDA 13.0、cuDNN 9.14.0、TensorRT 10.13、ONNX 與 engine，比較兩種語言的推論程序和 HTTP 服務。實驗設計與結果見 [#48](https://github.com/ycpss91255-lab/seggpt-rs/issues/48)。這份資料集獨立於桌機（#31）與 Jetson（#35），不可互相相減或合併。

量測程序沿用 [Jetson 對照](../jetson/README.md) 的 worker 與事件格式，本目錄提供 DGX 的排程、遙測、HTTP 與彙整。

## 量測方式

- 暖機格先跑 5 次不計，再記錄 100 筆，分前處理、session、後處理。冷啟動使用新程序，兩端都先解碼輸入，再建立 session 與執行 `malloc_trim(0)`。
- 每對程序的先後順序依輪次交換，佇列逐輪走完整個矩陣。95% 信賴區間以程序配對差計算。
- 每格開始前等待整機 CPU 忙碌低於 5% 且 GPU 使用率為 0。`nvidia-smi` 與 `/proc` 每 200 ms 取樣一次。
- J/inference 由 `nvidia-smi` 的 `power.draw` 積分，只含 GPU，不可用來比較語言。
- 不鎖 GPU 時脈，也不清除檔案快取。每格以 `mincore` 記錄模型檔的快取駐留頁數。
- N=8 的 CUDA arena 上限兩端都是 24 GiB，產品預設的 15 GiB 在此平台無法完成推論。

Python 的 `interpreter` 計到 worker 入口首次取時，後續量測工具匯入另列為 `harness`。舊資料的 `interpreter` 包含量測工具匯入。入口時間戳在匯入前取得，記憶體則在送出事件時取樣。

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
# 第二輪
run python3 -m tools.attribution.dgx.runner /ws/output/raw /ws/models $BIN/seggpt_rs \
  timing ablation faults audit sustain cpu
run python3 -m tools.attribution.dgx.http_runner /ws/output/raw /ws/models $BIN /ws/data/testset
run python3 -m tools.attribution.dgx.summary /ws/output/raw > summary.json
run python3 -m tools.attribution.dgx.public_data /ws/output/raw /ws/output/public.tar.gz --omit 主機名稱
```

中斷後以相同指令續跑，已完成的格會略過，失敗的格會保留為 `.attempt-N`。

## 第三輪

三種 GPU 後端為 CUDA、CUDA TF32 與 TensorRT。四個版本為 Python 原版（`baseline`）、最佳化 Python（`optimized`）、Rust 原版（`rust`）與最佳化 Rust（`rust-optimized`）。下表除 `cores` 的自由排程組外都綁定大核。`matrix`、`core`、`tail`、`boundary` 共用 glibc 設定（停用 mmap 配置，回收門檻 1 GiB）。

| 套件 | 固定條件與用途 |
| --- | --- |
| `matrix` | 三種後端、N=1／2／4／8，暖機後比較四版本 5 輪，以兩端最佳化版為主對照。前 3 輪另測只改前處理或後處理的效果，Python 涵蓋全部 N，Rust 限 N=1／8。這兩個 N 的前 3 輪另以 `optimized-cv1` 將 OpenCV 限為單執行緒，分別與兩端最佳化版比較。 |
| `core` | N=1，暖機後 CUDA 與 CUDA TF32 各跑 10 輪，TensorRT 跑 5 輪。比較 `optimized`、`shared` 與 `rust-optimized`。N=8 各後端只比較 `optimized` 與 `shared`，各跑 5 輪。舊資料仍以 `rust` 彙整。 |
| `tail` | 三種後端、N=1，四版本各跑 3 輪，每輪暖機後記錄 1,000 筆，檢查長尾延遲與 Python 垃圾回收。 |
| `startup` | CUDA、TensorRT，N=1，冷啟動 10 輪。比較原版 Python 與 Rust，另測 Python 位元組碼快取、重播張量及重播時省略 OpenCV 匯入的影響。 |
| `boundary` | 三種後端、N=1，Python 各跑 3 輪，每輪暖機後測 30 筆，單獨計時 OrtValue 輸出轉 NumPy。 |
| `cores` | CPU、N=1、10 個 intra-op 執行緒，兩種語言各跑 3 輪，比較暖機後自由排程與綁定大核的差異。 |

兩端最佳化版都開啟 `I48_PREPROCESS=preallocated` 與 `I48_POSTPROCESS=fast`，先在模型解析度套用門檻，再以最近鄰縮放遮罩。Rust 前後處理用單執行緒，Python 除 `optimized-cv1` 外沿用 OpenCV 的預設執行緒設定。載入 OpenCV 時，`ready.cv_threads` 記錄實際設定。啟用最佳化時會在 `ready` 前驗證結果，請用 `startup` 比較啟動時間。

`core` 的 `shared` 同時更換 ORT 核心並改走 C API。NumPy 直接檢視 OrtValue 的輸出，最後一個檢視釋放後才回收。`audit` 在三種後端的 N=1／8 另跑 `shared`，沿用原版前後處理，供比對函式庫、建置資訊、生效選項、預測張量與遮罩。

沿用上方的 `run` 與 `BIN`。先用 `worker --dump` 儲存 N=1 張量，再在第三輪輸出目錄跑 `audit`，讓 `startup` 能依載入清單檢查函式庫快取。`startup.py` 另測空程序、Python 直譯器、個別匯入與 Rust 說明指令，包含隔離啟動及單執行緒 OpenBLAS 匯入 NumPy，暖機一輪後計時 10 輪。

`startup` 的三項單獨對照為 `openblas1`（`OPENBLAS_NUM_THREADS=1`）、`isolated`（`-I -S`，補回工作區與套件路徑）、`lazy`（略過統計與非必要診斷匯入，延後匯入雜湊模組）。`lean` 合併三項設定，`tensors-lean` 再改用預存張量並省略 OpenCV。請用新的輸出目錄，避免續跑時混入舊版啟動階段。

`http_runner --workers` 在 CUDA、TensorRT 上固定 N=1，沿用上述 glibc 設定。Python 原版、最佳化 Python 與 Rust 原版各以 2／4 個獨立程序與 session 跑 3 輪，客戶端專用兩個小核。閉迴路並行數等於程序數，開迴路到達率取同組最慢版本試跑吞吐量的 80%。

```sh
OUT=/ws/output/round3
run python3 -m tools.attribution.dgx.worker --dump /ws/cache/tensors
run python3 -m tools.attribution.dgx.runner "$OUT" /ws/models "$BIN/seggpt_rs" audit
run python3 -m tools.attribution.dgx.runner "$OUT" /ws/models "$BIN/seggpt_rs" matrix core tail startup boundary cores
run python3 -m tools.attribution.dgx.startup "$OUT/startup.json" "$BIN"
run python3 -m tools.attribution.dgx.http_runner "$OUT" /ws/models "$BIN" /ws/data/testset --workers
run python3 -m tools.attribution.dgx.runner "$OUT" /ws/models "$BIN/seggpt_rs" startup --importtime
run python3 -m tools.attribution.dgx.png "$OUT/png.json" /ws/data/testset "$BIN/seggpt_rs"
run python3 -m tools.attribution.dgx.memory "$OUT/memory.json" /ws/models "$BIN" /ws/data/testset
run python3 -m tools.attribution.dgx.summary "$OUT" > "$WS/output/round3/summary.json"
run python3 -m tools.attribution.dgx.public_data "$OUT" /ws/output/round3.tar.gz --prefix round3 --omit 主機名稱
```

### 獨立診斷與彙整

請在計時佇列結束後依序執行診斷，避免互相干擾。

- `startup --importtime` 對每個 Python 啟動版本各跑一次 CUDA、N=1，將 `-X importtime` 紀錄存入 `imports-版本/importtime.log`，單位為微秒。
- `png` 取首筆測試案例的目標 PNG，交替執行 10 對程序。兩端先讀檔再解碼至 RGB，分別比較首次耗時和其後 30 次的中位數。
- `memory` 用 CUDA、TensorRT 與 N=1，對三個 HTTP 版本各跑 3 輪。每組啟動 1／2／4 個程序，各完成一筆推論後讀取 `smaps_rollup`。原始檔保留逐程序及加總的 RSS、PSS、USS（私有乾淨頁加私有髒頁）與匿名頁，單位為 KiB。彙整按程序數比較總量。

`summary` 將 Python 的 `interpreter` 和 Rust 的 `process` 統一列為 `runtime`，保留獨立的 `harness`。`load_ms` 從啟動算到建立 session 前，`trim_ms` 從 session 完成算到 `ready`，包含這段期間的驗證等工作。比較兩端的中位數只採用同輪配對完整的資料。公開封存包含上述診斷檔。

### HTTP 回應與核心配置

在彙整與封存前依序執行。只用測試集首例與第一個參考，N=2 時重複該參考。

```sh
run python3 -m tools.attribution.dgx.http_runner "$OUT" /ws/models "$BIN" /ws/data/testset --verify
run python3 -m tools.attribution.dgx.http_runner "$OUT" /ws/models "$BIN" /ws/data/testset --parser
run python3 -m tools.attribution.dgx.http_runner "$OUT" /ws/models "$BIN" /ws/data/testset --cores
```

- `--verify` 不計時。在 CUDA、TensorRT 的 N=1／2 下，`baseline`、`optimized`、`split`、`rust` 各送兩次，逐像素比對同組首次 `baseline` 回應。公開的 `http-verify.json` 記錄狀態、形狀、類別、遮罩長度、0／1 位元組的 SHA-256、真值比例與差異像素數，不含原文。回應錯誤、遮罩全真或全假、結果不一致時，寫完報告後以非零狀態結束。
- `--parser` 固定 N=1，在 CUDA、TensorRT 各用 1／2 個 worker 比較 `optimized`、`split` 與 Rust。`split` 只多開 `--split-multipart`，依行首邊界切割影像。
- `--cores` 固定 TensorRT、N=1、2 個 worker。客戶端固定用兩個小核，`split` 與 Rust 服務分別綁定 10 大核加 8 小核（`mixed`）或只用 10 大核（`big`）。固定並行數為 2，固定到達率取四組中最慢試跑吞吐量的 80%。

兩個計時對照各輪替跑 3 輪開、閉迴路，分開試跑，服務都設 `MALLOC_MMAP_MAX_=0`、`MALLOC_TRIM_THRESHOLD_=1073741824`。跨服務差異也受並行模型、執行緒排程與 JSON 編碼影響，無法單獨歸因於語言。

## 測試

```sh
PYTHONPATH=. python3 -m unittest discover -s tools/attribution/dgx/tests
```

前處理等價測試需要 NumPy 與 OpenCV，在量測容器內執行。
