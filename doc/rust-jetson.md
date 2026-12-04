# Jetson AGX Orin 上的 SegGPT Rust 推論

驗證環境為 Jetson AGX Orin 64 GB、L4T R36.5、JetPack 6.2。容器以 NVIDIA L4T R36.4.0 映像為基底，實機檢查所得版本為 CUDA 12.6.68、cuDNN 9.3.0.75、TensorRT 10.3.0.30。ORT 使用 Jetson AI Lab 的 aarch64 GPU wheel 1.24.0，提供 CUDA EP、TensorRT EP 和獨立的 `libonnxruntime.so.1.24.0`。 [Jetson AI Lab wheel](https://pypi.jetson-ai-lab.io/jp6/cu126/%2Bf/d98/0b934b9a29c1a/onnxruntime_gpu-1.24.0-cp310-cp310-linux_aarch64.whl)

桌機預設以 ORT API 31 編譯。Jetson 使用 Rust 1.92.0 與 `cargo build --locked --release --no-default-features --features jetson`，選用 API 24。兩個組態都透過 `load-dynamic` 讀取 `ORT_DYLIB_PATH`。

## 準備與執行

將 checkout 放入 `~/seggpt_rust_ws/src/`，並準備以下檔案。

| 工作區內路徑 | 內容 |
| --- | --- |
| `models/instance_n1.onnx`、`models/instance_n2.onnx` | N=1 與 N=2 的 instance FP32 ONNX |
| `data/testset/cases.json` 與相對路徑下的 PNG | 30 個 N=1、6 個 N=2 案例，含 hmbb |
| `data/torch-fp32/<案例 ID>/mask.png` | 同一組案例在桌機產生的 PyTorch FP32 參考遮罩 |

在 Jetson checkout 中執行以下指令。

```sh
just jetson-image
just jetson-build
just jetson-run cuda
just jetson-summary cuda
just jetson-run tensorrt
just jetson-summary tensorrt
```

可用 `just jetson-run cuda --n 1` 選擇單一 prompt 數，或用 `--case bike-packing-n1` 選擇單一案例。Recipe 在 `cache/jetson-models` 建立相對 symlink，將 instance 模型對應到批次執行檔使用的 `seggpt_n{N}.onnx` 命名。Cargo 與 TensorRT 快取位於 `cache/`，預設輸出位於 `output/rust-<EP>/`。

映像建置使用 `--network host`，因實機 Docker bridge 建置回報 veth `operation not supported`。Rust 編譯容器使用 host 網路取得 Cargo 依賴。推論容器使用 `--runtime nvidia --network none`。Rust 工具鏈與 Python 依賴均在容器內。

## 量測方式

每案暖機 3 次並量測 10 次。端到端時間涵蓋前處理、推論、後處理，排除 PNG 和結果檔案的讀寫。中位數合併同一 prompt 數的全部樣本。CUDA 與 TensorRT FP32 組態均關閉 TF32。TensorRT EP 優先執行，CUDA EP 接手 TensorRT 未分配的節點，CPU EP fallback 關閉。

逐案一致率為預測與桌機 PyTorch FP32 參考遮罩中相等像素的比例。每案門檻為 0.999。`just jetson-summary` 輸出分組統計、逐案一致率和延遲樣本。

冷啟動與記憶體使用同一套 Rust 前後處理與 EP 設定，在新程序讀入模型後執行第一筆推論。

```sh
just jetson-measure cuda bike-packing-n1
just jetson-measure cuda bike-packing-n2
just jetson-measure tensorrt bike-packing-n1 jetson-trt-n1-empty
just jetson-measure tensorrt bike-packing-n1 jetson-trt-n1-empty
```

TensorRT 第一遍使用新的 cache 目錄，第二遍重用同一批 engine。兩遍的 `startup_and_session_seconds` 差值可估計建置與序列化的額外時間。Engine 大小以該目錄的 `.engine` 位元組數加總。冷啟動是從程序啟動到第一筆前處理、推論與後處理完成，扣除採樣工具握手的閒置時間。記憶體記錄 session 載入後 RSS、程序 `VmHWM` 和系統 `MemAvailable`。Orin 的 CPU 與 GPU 共用實體記憶體，系統可用 RAM 採樣反映當時全機狀態。

## Orin 實測

本節初次量測均採用條件 A，使用 MAXN、關閉 jetson_clocks，風扇以 cool 自動調節。之後在同一設定用新的 SSH 連線以 jtop 和 `nvpmodel -q` 確認，採得風扇 46.7%／1,794 rpm、TJ／GPU 66.5°C。初次量測早於 500 ms 取樣開始。 [Issue #11 電源與散熱紀錄](https://github.com/ycpss91255-lab/seggpt-rs/issues/11#issuecomment-7399007008)

| 執行提供者 | Prompt 數 | 達到 0.999 | 最低一致率 | 端到端中位數 |
| --- | ---: | ---: | ---: | ---: |
| CUDA EP FP32 | 1 | 30/30 | 0.9999975605 | 811.431 ms |
| CUDA EP FP32 | 2 | 6/6 | 1.0000000000 | 1,578.295 ms |
| TensorRT EP FP32 | 1 | 30/30 | 0.9999975605 | 849.339 ms |
| TensorRT EP FP32 | 2 | 6/6 | 1.0000000000 | 2,112.811 ms |

兩個 EP 均只有 `india-n1` 的一致率為 0.9999975605，其他 35 案均為 1.0。正式映像各對 N=1 和 N=2 執行的 ORT profile 中，13 次推論的 kernel 都由 TensorRT EP 執行。README 所列 TF32 中位數為 516 ms，使用不同測試集和精度，僅供量級參考。 [Issue #11 CUDA 實測](https://github.com/ycpss91255-lab/seggpt-rs/issues/11#issuecomment-7398180646) [Issue #11 TensorRT 實測](https://github.com/ycpss91255-lab/seggpt-rs/issues/11#issuecomment-7398597936)

TensorRT 10.3 預設組態在 N=1 進入 FP32 tactic 搜尋，約 134 秒後建置失敗。日誌回報卷積 tactic 請求 196–198 MiB 時，CUDA 當下只剩 48 MiB 可用，最後錯誤為 `Could not find any implementation for node /model/decoder_pred/decoder_pred.0/Conv`。Rust 預設組態也在 N=1 和 N=2 重現相同錯誤。 [Issue #11 TensorRT 探測](https://github.com/ycpss91255-lab/seggpt-rs/issues/11#issuecomment-7398052712)

FP32 使用 builder optimization level 0、2 GiB workspace 後，兩份原始 ONNX 各成功建置一份 SM87 engine。 [ORT TensorRT EP 選項](https://onnxruntime.ai/docs/execution-providers/TensorRT-ExecutionProvider.html) [TensorRT 10.3 BuilderConfig](https://docs.nvidia.com/deeplearning/tensorrt/archives/tensorrt-1030/api/python_api/infer/Core/BuilderConfig.html) [Issue #11 N=1 engine](https://github.com/ycpss91255-lab/seggpt-rs/issues/11#issuecomment-7398341129)

| Prompt 數 | Engine 大小 | 空快取 session 初始化（ORT profile） | 空／有快取的啟動階段差 |
| ---: | ---: | ---: | ---: |
| 1 | 1,519,681,172 bytes | 21.956 s | 14.640 s |
| 2 | 1,526,270,724 bytes | 24.284 s | 17.019 s |

ORT profile 的 session 初始化包含圖最佳化、engine 建置、序列化與載入。空／有快取的啟動階段差估計建置與序列化額外耗時。

| 執行提供者 | Prompt 數 | 快取 | 冷啟動 | 閒置 RSS | 程序峰值 RSS | 推論最低系統可用 RAM |
| --- | ---: | --- | ---: | ---: | ---: | ---: |
| CUDA FP32 | 1 | — | 3.292 s | 2.51 GiB | 5.01 GiB | 50.75 GiB |
| CUDA FP32 | 2 | — | 4.210 s | 2.38 GiB | 6.96 GiB | 50.37 GiB |
| TensorRT FP32 | 1 | 空 | 23.648 s | 5.40 GiB | 11.94 GiB | 48.55 GiB |
| TensorRT FP32 | 1 | 已有 engine | 9.036 s | 5.18 GiB | 11.83 GiB | 48.90 GiB |
| TensorRT FP32 | 2 | 空 | 27.291 s | 6.21 GiB | 12.21 GiB | 48.43 GiB |
| TensorRT FP32 | 2 | 已有 engine | 10.316 s | 5.99 GiB | 12.07 GiB | 48.86 GiB |

冷啟動與 RSS 每組取一筆 bike-packing 資料，記憶體峰值包含 session 建立期間。 [Issue #11 CUDA 冷啟動](https://github.com/ycpss91255-lab/seggpt-rs/issues/11#issuecomment-7398336955)

## 較高的 TensorRT builder level

使用同一組模型、FP32、關閉 TF32，並讓每次建置獨占 GPU。失敗組的耗時從 TensorRT EP 載入 plugins 的第一筆日誌計到 builder 回報錯誤。表中的需求和可用容量取自 TensorRT tactic 診斷。

| Builder level | Workspace 上限 | Prompt 數 | 建置結果 | 耗時 | Tactic 需求／可用 |
| ---: | ---: | ---: | --- | ---: | --- |
| 3 | 512 MiB | 1 | decoder Conv 無可用 tactic | 約 146 s | 196–198／50 MiB |
| 3 | 512 MiB | 2 | decoder Conv 無可用 tactic | 約 257 s | 394／55 MiB |
| 3 | 2 GiB | 1 | decoder Conv 無可用 tactic | 約 145 s | — |
| 3 | 2 GiB | 2 | decoder Conv 無可用 tactic | 約 258 s | 394／43 MiB |
| 2 | 2 GiB | 1 | decoder Conv 無可用 tactic | 約 145 s | — |
| 2 | 2 GiB | 2 | 產出 SM87 engine | 空快取冷啟動 270.079 s | — |

Level 2 的 N=2 engine 為 1,526,269,892 bytes，六案遮罩皆與桌機 FP32 逐像素相同。端到端中位數 1,577.735 ms，與同一條件的 CUDA FP32 相差 0.560 ms，單輪測試無法判定速度有差。 [Issue #11 level 2 實測](https://github.com/ycpss91255-lab/seggpt-rs/issues/11#issuecomment-7399278769)

## 首輪 Orin PyTorch

| 精度 | Prompt 數 | 達到 0.999 | 最低一致率 | 端到端中位數 |
| --- | ---: | ---: | ---: | ---: |
| FP32 | 1 | 30/30 | 1.0 | 937.639 ms |
| FP32 | 2 | 6/6 | 1.0 | 1,822.392 ms |
| TF32 | 1 | 29/30 | 0.9988436768 | 557.816 ms |
| TF32 | 2 | 6/6 | 0.9998633880 | 1,038.591 ms |

首輪為條件 A。TF32 的 `india-n1` 低於門檻。FP32 的 500 ms 系統取樣涵蓋後段，完整同步採樣由後續矩陣提供。 [Issue #11 PyTorch FP32](https://github.com/ycpss91255-lab/seggpt-rs/issues/11#issuecomment-7399176550)

## 電源與散熱矩陣

在新 SSH 連線的 Orin checkout 執行同一個指令，依序量測 A 與 B，或以 `A`、`B` 只執行其中一組。

```sh
bash rust/jetson/matrix.sh AB
```

須先準備前述 Rust 容器、`jetson-build` 及 `jetson-measure` 的 worker，以及能執行 `tools/onnx_export/torch_ref.py` 的 L4T PyTorch 映像。PyTorch 映像以 `dustynv/l4t-pytorch:r36.4.0` 為基底，容器內另裝 NumPy 1.x、timm 0.9.7、fairscale 0.4.13、fvcore、yacs 0.1.8 與 PyYAML。權重放在 `models/seggpt_vit_large.pth`。必要時可設定 `SEGGPT_JETSON_IMAGE` 和 `SEGGPT_JETSON_TORCH_IMAGE`。

結果位於 `output/jetson-matrix/<UTC 時間>/<A 或 B>/<後端>/n<N>/`。每組記錄前後的 jtop 與 nvpmodel 快照、500 ms tegrastats、冷啟動及 RSS、逐案一致率和延遲。B 的切換由監督者處理。程式寫出 `cache/clocks/request-on` 後等待新的 `ack-on`，並驗證 MAXN、jetson_clocks 開啟和風扇全速。測試結束或程式收到中止訊號時寫出 `request-off`、等待 `ack-off`，再唯讀確認還原到 A。每個 B 結果目錄保存兩份 ack。

A 的完整重測維持 MAXN、jetson_clocks 關閉及 cool 自動。確認 A 的所有 GPU 工作完成後，B 的 ack 與 jtop 快照顯示 MAXN、jetson_clocks 開啟、GPU 最低與最高均為 1300.5 MHz、風扇固定 100%，切換時約 3,166 rpm。 [Issue #11 A 完成與 B 快照](https://github.com/ycpss91255-lab/seggpt-rs/issues/11#issuecomment-7400609895)

每個條件先用空 engine cache 測試 TensorRT 預設 builder 與 level 3／2 GiB。每次建置前另寫 `request-dropcaches`，等待新的 `ack-dropcaches`，並保存 ack 和每 500 ms 的 `MemFree`、`MemAvailable`、`Cached`。正常 CUDA、level 0 TensorRT 與 PyTorch 跑次會記錄沒有針對該跑次送出清 cache 請求。

NVIDIA 說明 Tegra 的 GPU 與 CPU 共用 DRAM，`cudaMemGetInfo()` 是當下快照、排除 swap，可能低於系統回收記憶體後的可分配容量。此說明未將 CUDA 的數值定義成 Linux `MemFree`。以已完成的 tactic 日誌判斷 page cache 的因果仍須對照清除前後的 `MemFree`、`MemAvailable`、`Cached` 與建置結果。 [CUDA for Tegra Application Note](https://docs.nvidia.com/cuda/cuda-for-tegra-appnote/index.html) [CUDA Runtime Memory API](https://docs.nvidia.com/cuda/cuda-runtime-api/group__CUDART__MEMORY.html)

### 清 cache 的首批結果

條件 A 下，預設 builder 的 N=1 在清 cache 這輪產出 1,519,778,268 bytes engine，冷啟動 158.322 秒。30/30 案達標，最低一致率 0.9999975605，端到端中位數 634.877 ms。第一筆 ack 先包含清除前的數值，MemFree 在程序啟動後約 2 秒才大幅上升；該筆保留完整 ack 與啟動當時讀到的版本。預設 builder 原先失敗，清除後的結果支持進一步驗證記憶體回收對 tactic 搜尋的影響。 [Issue #11 建置結果](https://github.com/ycpss91255-lab/seggpt-rs/issues/11#issuecomment-7399451627) [Issue #11 builder 更正](https://github.com/ycpss91255-lab/seggpt-rs/issues/11#issuecomment-7399538884)

條件 A 下，預設 builder 的 N=2 在完整 ack 後才開始，產出 1,526,300,668 bytes engine，冷啟動 276.260 秒。清除前後 MemFree 為 54,172,140／62,385,232 KiB，Cached 為 4,171,020／491,748 KiB。 [Issue #11 N=2 清 cache](https://github.com/ycpss91255-lab/seggpt-rs/issues/11#issuecomment-7399638234)

條件 A 下，明確指定 level 3、2 GiB workspace 並於完整 ack 後建置，N=1／N=2 engine 各為 1,519,778,868／1,526,334,092 bytes，空快取冷啟動 160.326／279.264 秒。兩組共 36 案皆達標。N=1 中位數 631.583 ms，N=2 為 1,578.913 ms；N=2 與 CUDA FP32 初測差距小於 1 ms。 [Issue #11 level 3 N=1](https://github.com/ycpss91255-lab/seggpt-rs/issues/11#issuecomment-7399815003) [Issue #11 level 3 N=2](https://github.com/ycpss91255-lab/seggpt-rs/issues/11#issuecomment-7399958948)

條件 B 四組都在收到完整清 cache ack 後才啟動。預設 builder 與明確指定 level 3／2 GiB 的兩份 engine 各完成 36/36。N=1 最低一致率為 0.9999975605，兩組 N=2 的六案均逐像素相同。level 3 N=2 建置期間，500 ms 採樣的最低 MemFree 為 38.92 GiB。 [Issue #11 B 組清 cache 實測](https://github.com/ycpss91255-lab/seggpt-rs/issues/11#issuecomment-7401173829)

| B 的 builder | N | Engine 大小（bytes） | 空快取冷啟動（s） | 啟動與 session（s） |
| --- | ---: | ---: | ---: | ---: |
| 預設 | 1 | 1,519,743,940 | 148.512 | 147.901 |
| 預設 | 2 | 1,526,294,820 | 270.646 | 269.092 |
| Level 3／2 GiB | 1 | 1,519,743,940 | 148.444 | 147.830 |
| Level 3／2 GiB | 2 | 1,526,322,708 | 268.391 | 266.834 |

主矩陣的 24 組皆完成。兩組電源條件下，CUDA、TensorRT 各組與 PyTorch FP32 均達標。PyTorch TF32 在 A、B 都為 35/36，唯一低於 0.999 的案例為 `india-n1`。B 首輪的還原於 04:56:18 UTC 取得 ack，另由 jtop 複驗 MAXN、jetson_clocks 關閉、風扇恢復 cool 自動。 [Issue #11 主矩陣與還原](https://github.com/ycpss91255-lab/seggpt-rs/issues/11#issuecomment-7401832321)

## 落地評估的量測方式

`deployment.json` 保存每案樣本的 p50、p90、p99、min、max，序列推論吞吐量為樣本數除以端到端樣本總秒數。以每 500 ms 的 tegrastats 瞬時值彙整 `VIN_SYS_5V0`、`VDD_GPU_SOC`、`VDD_CPU_CV`。功耗區間由每案結果寫入時間與暖機後的 10 個端到端計時樣本估算，會受寫檔時間與取樣頻率影響。能耗為區間內能量加總除以涵蓋推論次數。NVIDIA 的 AGX Orin 電源監測表將 `VIN_SYS_5V0` 定義為 5 V 系統軌。模組估計以同一樣本的三條軌相加，並分別提供 5 V 軌與模組估計的 J/inference。全開發板與外接設備耗能需外部輸入電表。 [NVIDIA Orin 電源監測](https://docs.nvidia.com/jetson/archives/r36.4.4/DeveloperGuide/SD/PlatformPowerAndPerformance/JetsonOrinNanoSeriesJetsonOrinNxSeriesAndJetsonAgxOrinSeries.html) [NVIDIA tegrastats](https://docs.nvidia.com/jetson/archives/r36.4.4/DeveloperGuide/AT/JetsonLinuxDevelopmentTools/TegrastatsUtility.html)

CPU、GPU、SOC0–2 與 TJ 記錄起始可觀測值及推論區間平均與最高值，GPU 溫度可由 jtop 補齊；CV0–2 若 DLA 未上線，標為 offline。CPU、GPU、EMC 時脈與風扇 PWM／rpm 由 jtop 取樣，實際間隔依原始時戳，Linux thermal cooling states 保留原始樣本。節流欄表示是否觀測到 thermal throttle alert，取樣缺失時保留未知。RSS 與系統可用 RAM 分別呈現，Orin GPU 與 CPU 共用實體 DRAM。

下列指令在已還原的 Orin 使用 GPU 互斥鎖，依序跑 A、B。每個條件用 Rust CUDA、Rust TensorRT 和 PyTorch FP32 各持續約 600 秒，固定 bike-packing N=1 並保留同一個 session。比較首尾各 120 秒的延遲、溫度及時脈。持續負載前取 20 秒板上閒置功耗，環境快照、原始採樣與部署彙整放在同一目錄。

```sh
bash rust/jetson/matrix.sh AB sustain 600
```

原定六個 600 秒測試均完成，各重複遮罩都與桌機 FP32 的 bike-packing-n1 逐像素相同。取樣未見節流警示。原定長測後於 06:02:10 UTC 取得第二次 ack-off，jtop 複驗 MAXN、時脈解除鎖定及 cool 自動風扇。 [Issue #11 六組長測與第二次還原](https://github.com/ycpss91255-lab/seggpt-rs/issues/11#issuecomment-7403017597)

另外用同一份 B 組完整清 cache 後、以預設 builder 建出的 N=1 engine 重測 A、B 各 600 秒。這能固定 engine，觀察時脈與散熱的影響。兩組掛載同一個唯讀 engine cache，結果保留來源大小與清 cache ack，且沒有為重用跑次再清 cache。

```sh
SEGGPT_JETSON_PREBUILT_RESULTS="$HOME/seggpt_rust_ws/output/jetson-matrix/20261204T024923Z/B/drop-default/n1" \
  bash rust/jetson/matrix.sh AB sustain-prebuilt 600
```

### 落地評估

延遲為端到端。冷啟動欄採用已有 engine 的 TensorRT 跑次，建置冷啟動見前節。功耗為推論期間的模組三軌估計。原始資料及逐軌、逐溫度點、頻率、風扇與記憶體的完整統計保存在各結果目錄的 `deployment.json` 和 500 ms 取樣檔。

| 條件／後端 | N | 達標 | p50／p90／p99（ms） | min／max（ms） | inference/s | 模組平均／峰值（W） | 模組 J/inference | CPU／GPU／TJ 最高（°C） | 冷啟動（s） | 閒置／峰值 RSS（GiB） | 推論最低可用 RAM（GiB） | 節流警示 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| A／CUDA FP32 | 1 | 30/30 | 811.52／811.98／813.45 | 797.14／813.58 | 1.235 | 52.84／54.91 | 42.80 | 71.09／72.62／72.81 | 3.763 | 2.37／4.87 | 51.45 | 未觀測到 |
| A／CUDA FP32 | 2 | 6/6 | 1,580.64／1,581.33／1,582.64 | 1,558.34／1,584.03 | 0.633 | 53.69／56.28 | 84.81 | 71.59／72.66／73.00 | 4.225 | 2.38／6.96 | 47.26 | 未觀測到 |
| A／TensorRT level 0 FP32 | 1 | 30/30 | 851.28／852.59／853.61 | 831.85／854.09 | 1.176 | 54.37／57.97 | 46.22 | 71.59／73.28／73.12 | 9.037 | 5.18／11.83 | 48.91 | 未觀測到 |
| A／TensorRT level 0 FP32 | 2 | 6/6 | 2,113.98／2,115.98／2,117.51 | 2,092.26／2,117.58 | 0.474 | 50.28／54.72 | 106.18 | 70.09／70.72／70.84 | 10.825 | 5.99／12.06 | 48.86 | 未觀測到 |
| A／PyTorch FP32 | 1 | 30/30 | 936.26／938.43／942.16 | 931.08／945.59 | 1.068 | 47.55／49.96 | 44.52 | 69.81／71.09／71.19 | 17.242 | 2.02／3.64 | 50.69 | 未觀測到 |
| A／PyTorch FP32 | 2 | 6/6 | 1,820.11／1,822.63／1,826.72 | 1,811.21／1,826.76 | 0.550 | 49.56／52.91 | 90.18 | 69.78／71.44／71.59 | 16.601 | 2.02／5.12 | 52.60 | 未觀測到 |
| A／PyTorch TF32 | 1 | 29/30 | 554.01／557.15／559.91 | 543.02／561.08 | 1.805 | 42.22／44.47 | 23.39 | 68.00／67.00／68.00 | 15.720 | 2.02／3.64 | 53.93 | 未觀測到 |
| A／PyTorch TF32 | 2 | 6/6 | 1,038.32／1,040.71／1,042.72 | 1,030.15／1,042.98 | 0.964 | 43.43／45.77 | 45.06 | 67.22／66.09／67.22 | 16.423 | 2.02／5.09 | 52.64 | 未觀測到 |
| A／TensorRT 預設 FP32，清 cache 實驗 | 1 | 30/30 | 634.88／635.36／636.72 | 617.09／636.92 | 1.578 | 50.74／54.10 | 32.15 | 69.78／71.38／71.66 | 9.355 | 5.17／11.83 | 52.37 | 未觀測到 |
| A／TensorRT 預設 FP32，清 cache 實驗 | 2 | 6/6 | 1,576.60／1,578.92／1,579.20 | 1,557.92／1,579.32 | 0.635 | 45.63／49.34 | 71.87 | 67.84／69.25／69.25 | 10.456 | 5.99／12.06 | 52.22 | 未觀測到 |
| A／TensorRT level 3 FP32，清 cache 實驗 | 1 | 30/30 | 631.58／632.03／633.34 | 612.04／633.71 | 1.587 | 51.32／55.46 | 32.34 | 70.88／72.12／72.47 | 9.353 | 5.17／11.83 | 52.70 | 未觀測到 |
| A／TensorRT level 3 FP32，清 cache 實驗 | 2 | 6/6 | 1,578.91／1,579.96／1,581.34 | 1,562.00／1,581.70 | 0.634 | 45.42／48.73 | 71.65 | 68.19／69.19／69.22 | 10.062 | 5.99／12.06 | 52.33 | 未觀測到 |
| B／CUDA FP32 | 1 | 30/30 | 788.22／789.09／789.47 | 787.61／789.98 | 1.268 | 54.50／55.59 | 42.97 | 65.62／66.25／66.25 | 3.734 | 2.38／4.87 | 49.89 | 未觀測到 |
| B／CUDA FP32 | 2 | 6/6 | 1,543.82／1,545.55／1,545.88 | 1,542.63／1,545.89 | 0.648 | 54.93／56.58 | 84.82 | 66.16／66.75／66.75 | 4.241 | 2.38／6.96 | 45.72 | 未觀測到 |
| B／TensorRT level 0 FP32 | 1 | 30/30 | 822.91／824.14／825.24 | 820.42／826.00 | 1.215 | 55.97／59.26 | 46.05 | 66.44／67.44／67.44 | 8.626 | 5.18／11.83 | 48.91 | 未觀測到 |
| B／TensorRT level 0 FP32 | 2 | 6/6 | 2,083.29／2,084.44／2,085.01 | 2,081.15／2,085.09 | 0.480 | 51.03／54.92 | 106.31 | 64.19／64.12／64.19 | 10.293 | 5.99／12.06 | 48.84 | 未觀測到 |
| B／PyTorch FP32 | 1 | 30/30 | 899.39／900.85／902.26 | 897.50／904.69 | 1.112 | 49.45／51.63 | 44.48 | 64.00／64.88／64.88 | 16.644 | 2.02／3.64 | 50.58 | 未觀測到 |
| B／PyTorch FP32 | 2 | 6/6 | 1,784.47／1,785.46／1,787.04 | 1,782.15／1,787.82 | 0.560 | 50.88／53.81 | 90.80 | 63.53／65.03／65.03 | 15.882 | 2.02／5.12 | 50.65 | 未觀測到 |
| B／PyTorch TF32 | 1 | 29/30 | 511.05／512.47／514.18 | 508.49／514.49 | 1.957 | 45.53／46.98 | 23.27 | 61.91／60.88／61.75 | 15.345 | 2.02／3.64 | 52.42 | 未觀測到 |
| B／PyTorch TF32 | 2 | 6/6 | 992.75／994.68／995.73 | 990.44／996.52 | 1.007 | 45.31／46.97 | 44.99 | 60.31／60.03／60.38 | 15.992 | 2.03／5.09 | 51.08 | 未觀測到 |
| B／TensorRT 預設 FP32，清 cache 實驗 | 1 | 30/30 | 600.51／600.78／601.35 | 600.01／601.72 | 1.665 | 53.97／56.65 | 32.41 | 65.31／66.44／66.44 | 8.715 | 5.17／11.83 | 51.79 | 未觀測到 |
| B／TensorRT 預設 FP32，清 cache 實驗 | 2 | 6/6 | 1,538.68／1,539.64／1,540.20 | 1,537.81／1,540.25 | 0.650 | 47.03／49.82 | 72.37 | 61.62／62.72／62.72 | 9.673 | 5.99／12.06 | 48.90 | 未觀測到 |
| B／TensorRT level 3 FP32，清 cache 實驗 | 1 | 30/30 | 600.81／601.13／602.10 | 600.41／602.68 | 1.664 | 53.84／56.65 | 32.35 | 64.62／66.09／65.94 | 8.590 | 5.17／11.83 | 51.80 | 未觀測到 |
| B／TensorRT level 3 FP32，清 cache 實驗 | 2 | 6/6 | 1,540.01／1,540.48／1,540.94 | 1,539.10／1,540.99 | 0.649 | 47.25／50.41 | 72.76 | 61.62／62.69／62.69 | 9.565 | 5.99／12.06 | 48.91 | 未觀測到 |

節流警示取自 jtop 和 Linux cooling state 的有效取樣。第一筆 A 組清 cache 的 N=1 僅有後段 jtop 串流，GPU 溫度與節流欄的涵蓋時間較短。

### 持續負載

| 條件／後端 | 時間（s） | 重複案例達標 | 首／尾 p50（ms） | 首／尾 TJ 平均（°C） | 首／尾 GPU 平均（MHz） | 模組閒置（W） | 模組平均／峰值（W） | 模組 J/inference | 峰值 RSS（GiB） | 節流警示 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| A／CUDA FP32 | 600.0 | 57/57 | 813.65／813.73 | 63.73／71.76 | 1,300.50／1,300.50 | 7.95 | 52.78／54.73 | 42.88 | 6.97 | 未觀測到 |
| A／TensorRT level 0 FP32 | 600.0 | 54/54 | 855.16／855.04 | 70.07／72.88 | 1,300.50／1,300.50 | 8.53 | 54.61／58.48 | 46.62 | 11.94 | 未觀測到 |
| A／PyTorch FP32 | 600.0 | 46/46 | 939.11／939.21 | 69.13／69.66 | 1,300.50／1,300.50 | 8.81 | 47.73／50.25 | 44.81 | 3.80 | 未觀測到 |
| B／CUDA FP32 | 600.0 | 59/59 | 789.17／788.47 | 66.31／67.07 | 1,300.50／1,300.50 | 11.37 | 54.85／56.11 | 43.26 | 6.97 | 未觀測到 |
| B／TensorRT level 0 FP32 | 600.0 | 56/56 | 831.95／830.78 | 64.48／67.60 | 1,300.50／1,300.50 | 11.17 | 56.13／59.08 | 46.65 | 11.94 | 未觀測到 |
| B／PyTorch FP32 | 600.0 | 48/48 | 901.88／899.55 | 63.80／64.71 | 1,300.50／1,300.50 | 11.25 | 49.70／51.85 | 44.74 | 3.89 | 未觀測到 |
| A／TensorRT 預設 FP32，清 cache 實驗 | 600.0 | 74/74 | 623.95／623.66 | 66.59／72.08 | 1,300.50／1,300.50 | 8.28 | 52.07／57.78 | 32.40 | 11.84 | 未觀測到 |
| B／TensorRT 預設 FP32，清 cache 實驗 | 600.0 | 77/77 | 601.61／601.00 | 66.19／67.53 | 1,300.50／1,300.50 | 11.38 | 54.24／56.81 | 32.61 | 11.84 | 未觀測到 |

追加長測的 A、B 使用同一份 1,519,743,940 bytes 的預設 TensorRT engine。B 的尾段 p50 比 A 低約 3.6%，尾段 TJ 平均低 4.55°C，三軌模組能耗約為 32.40／32.61 J/inference。八個持續跑次的重複遮罩都與桌機 FP32 逐像素相同，感測紀錄中未觀測到節流警示。最終 `request-off` 於 06:24:47 UTC 取得 `ack-off`，另以 jtop 複驗 MAXN、jetson_clocks 關閉與 cool 自動風扇，並確認沒有 benchmark 容器繼續執行。 [Issue #11 最終長測與還原](https://github.com/ycpss91255-lab/seggpt-rs/issues/11#issuecomment-7403428733)

整理落地數據時，N=1 的預設 TensorRT engine 在 A、B 都比同組 CUDA FP32 低約 22–24% 的端到端 p50，模組估計每次推論約 32 J，CUDA 約 43 J。N=2 的暖機後 p50 相近，TensorRT 預設 engine 的模組估計約 72 J/inference，CUDA 約 85 J/inference。預設 builder 空快取冷啟動約 149–276 秒，重用快取約 9–10 秒，程序峰值 RSS 約 12 GiB。清 cache 的建置結果支持 page cache 狀態會影響此次 tactic 搜尋；資料未證實 CUDA 的可用量等於 Linux `MemFree`。
