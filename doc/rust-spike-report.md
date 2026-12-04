# SegGPT Rust 推論可行性報告

**可以將 SegGPT 的推論後端重構為 Rust。** 桌機正式部署採固定 prompt 數的 ONNX 與預建 TensorRT EP FP32。Rust API 已驗證 instance、semantic 與多類別行為，正式映像與 CI 已落地。Jetson AGX Orin 已完成實機驗證，部署取捨見下文。[Rust 重構主議題 #1](https://github.com/ycpss91255-lab/seggpt-rs/issues/1)、[Jetson 實機驗證 #11](https://github.com/ycpss91255-lab/seggpt-rs/issues/11)

seggpt-rs #12（原 seggpt #44）的受測 Rust 配置曾比 Python 有更高的閒置 RSS。seggpt-rs #14（原 seggpt #54）的 Rust CUDA 實驗中，`malloc_trim(0)` 使閒置匿名頁由 1,364.5 降至 252.8 MiB（減少 1,111.7 MiB），顯示差額主要是 allocator 已釋放但仍駐留的頁面。正式映像以 `malloc_trim(0)` 將可回收頁面交還系統，TensorRT 採預建 EPContext engine 以縮短初始化。重測中，兩種正式 Rust 配置的閒置及觀測峰值 RSS 都低於同輪精簡 Python。[Rust 記憶體與冷啟動](rust-memory.md)

## ONNX 匯出與遮罩一致率

#35 依 prompt 數分別匯出 N=1、2、4、8 的 ONNX。多 prompt 圖保留 feature ensemble。精度集為 DAVIS 2017 val 的 35 個案例（30 個 N=1、5 個 N=2），加上 1 個 N=2 的 hmbb 回歸案例，共 36 個。原本 35 張私有基準在此環境不可取得。輸入統一存為 PNG。像素一致率以每個案例相同遮罩像素的比例計算，逐案例門檻為 ≥ 0.999。來源為 `output/compare/summary.md`、`output/gh/testset.md`、`output/rust-compare/summary.md` 與 [原可行性報告 #8](https://github.com/ycpss91255-lab/seggpt-rs/issues/8)。

下表每對數值依 N=1／N=2 排列。IoU 先逐案例計算，再在各組取平均。來源為 `output/compare/summary.md`（#35 Python ORT 驗證）與 `output/rust-compare/summary.md`（#36 完整比對）。

| 路徑 | 達標數 | 最低像素一致率 | 對 FP32 平均 IoU | 對 GT 平均 IoU |
| --- | --- | --- | --- | --- |
| PyTorch FP32 | 30/30 ／ 6/6 | 1 ／ 1 | 1 ／ 1 | 0.65403955 ／ 0.73050268 |
| PyTorch TF32 | 30/30 ／ 6/6 | 0.99914374 ／ 0.99993169 | 0.99869128 ／ 0.9996636 | 0.65418398 ／ 0.73039564 |
| Python ORT CUDA FP32 | 30/30 ／ 6/6 | 0.99999756 ／ 1 | 0.99999972 ／ 1 | 0.65403955 ／ 0.73050268 |
| Rust CUDA FP32 | 30/30 ／ 6/6 | 0.99999756 ／ 1 | 0.99999972 ／ 1 | 0.65403955 ／ 0.73050268 |
| Rust CUDA-TF32 | 30/30 ／ 6/6 | 0.99986583 ／ 0.99987802 | 0.9994232 ／ 0.9996573 | 0.65390349 ／ 0.73036661 |
| Rust TensorRT EP FP32 | 30/30 ／ 6/6 | 0.99999756 ／ 1 | 0.99999972 ／ 1 | 0.65403955 ／ 0.73050268 |

各路徑皆通過 36/36，hmbb 的 GT IoU 皆為 0.93838305，通過 > 0.9 門檻。三條 Rust 路徑的前處理皆與 Python 一致（30/30、6/6）。Python ORT 的原始預測最大絕對差為 0.0005491972／0.00035643578。逐案例數值見 `output/compare/summary.json` 與 `output/rust-compare/summary.json`，組別數值見各自的 Markdown 摘要。

## 桌機推論延遲

RTX 5070 Ti／WSL2 的 #36 交錯 sweep 以同一案例重複 prompt，採用預建 TensorRT engine。每案例每輪暖機 3 次、記錄 10 次，再依 N 合併樣本取中位數。端到端涵蓋前處理、推論與後處理，排除檔案 I/O、模型與 session 載入。PyTorch 計時來自 `SegGPTBackend.infer()`，Rust 從已解碼影像開始。下表單位為 ms，精度沿用摘要的小數位。來源為 `output/rust-compare/summary.md` 的「Prompt 數量 sweep」及 [量測方法](rust-ort.md)。

| N | PyTorch FP32 | PyTorch TF32 | Rust CUDA FP32 | Rust CUDA-TF32 | Rust TensorRT EP FP32 |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 203.64373 | 109.27239 | 121.24663 | 101.01804 | 104.81914 |
| 2 | 456.58774 | 202.96988 | 239.03203 | 199.71373 | 204.75874 |
| 4 | 896.72011 | 383.36414 | 474.58425 | 399.19689 | 404.51485 |
| 8 | 1720.4242 | 751.43452 | 1036.1283 | 884.83619 | 799.4768 |

同為 ORT CUDA FP32 時，Python 與 Rust 在正式案例組的 `session.run` 分別為 113.43079／113.77448 ms（N=1）與 225.78754／225.6516 ms（N=2），兩組的 p10–p90 都重疊。切換至 TensorRT 後，Rust FP32 的端到端 sweep 在各 N 均縮短。與 PyTorch TF32 的相對表現則隨 N 改變。來源為 `output/rust-compare/summary.md`。

## FP16 與混合精度（#48）

PyTorch CUDA autocast 僅包住模型 forward，輸出恢復 FP32 後沿用既有後處理。它通過 36/36，最低一致率 0.999517。TensorRT 全圖開放 FP16、以及加上 LayerNorm FP32 fallback 的版本，均為 0/36。強型別 TensorRT 以顯式 Cast 指定算子張量精度，透過 EPContext 載入序列化 engine。TensorRT 的融合層可由 Inspector 查核可見的張量精度，融合內部算術仍有觀測限制。仿 autocast、attention-fp32、decoder-fp32、last4-fp32 各通過 34/36。來源為 [混合精度實驗](fp16-mixed.md) 與 `output/fp16-mixed/summary.md`。

下表為 #48 正式案例端到端中位數（ms），採同一份實驗摘要中的對照組。來源為 `output/fp16-mixed/summary.md`。

| 路徑 | 達標數 | 最低一致率 | N=1 | N=2 |
| --- | ---: | ---: | ---: | ---: |
| PyTorch autocast | 36/36 | 0.999517 | 95.54 | 163.65 |
| ORT TensorRT EP FP32 | 36/36 | 0.999998 | 100.61 | 198.98 |
| strong-fp32 | 36/36 | 0.999998 | 108.71 | 214.80 |
| early-mlp-fp16 | 36/36 | 0.999114 | 96.39 | 188.78 |

`early-mlp-fp16` 只將 encoder 前 12 個 block 的 MLP 線性層降為 FP16，attention、patch embedding 與 decoder 保留 FP32。它對現行 ORT TensorRT EP FP32 的端到端改善為 4.2%／5.1%，最低一致率距門檻僅 0.000114。**部署維持 ORT TensorRT EP FP32**，混合配置可留作桌機選項並在目標硬體重驗。來源為 [混合精度實驗](fp16-mixed.md)。

## 部署比較（seggpt-rs #12，原 seggpt #44）

冷啟動是新程序啟動至首次推論及後處理完成，扣除閒置採樣的握手等待。RSS 在模型初始化後、送入請求前取樣。採同一個 DAVIS N=1 FP32 案例，各模式取 3 輪中位數。上游 Conda 為參考，精簡 Python 於另一時段採相同規則量測。三者掛載模型與資料。來源為 [部署量測](deploy-quant.md)、`output/i44/summary.md` 與 `output/i44/runtime{,-python-slim}.json`。

| 指標 | 上游 Conda | 精簡 Python | Rust |
| --- | ---: | ---: | --- |
| Docker 本機占用（GB） | 12.249 | 10.579 | 6.149 |
| Docker 壓縮內容（GB） | 4.29 | 3.9 | 2.37 |
| 語言層依賴盤點 | 134 個 pip 可見套件 | 48 個 pip 可見套件 | 26 個唯一 normal crate，含本體 |
| 冷啟動（秒） | 24.95 | 24.94 | CUDA 9.24／TensorRT 空 cache 58.96／有 cache 16.42 |
| 閒置 host RSS（MiB） | 812.07 | 767.98 | CUDA 1625.45／TensorRT 空 cache 7497.45／有 cache 5677.50 |
| Trivy CVE／公告 | 7642／7645 | 246／264 | 24／24 |
| pip-audit 或 cargo-audit CVE／公告 | 98／100 | 0／0 | 0／0 |

依賴數的盤點單位不同。Trivy 使用同一快照，Python 映像涵蓋可辨識的 OS 和語言套件，Rust 命中來自 OS 套件。手動複製的 ORT、CUDA、cuDNN、TensorRT 函式庫有辨識缺口。pip-audit 分別覆蓋 Conda 的 126/134 與精簡 Python 的 46/48，後者跳過 CUDA 版 torch 與 torchvision。cargo-audit 涵蓋 46 筆 lockfile 依賴。來源為 [部署掃描口徑](deploy-quant.md) 與 `output/i44/summary.md`。

離線模型載入 PoC 以本地標記為觀測值。一般 pickle 模式的 `torch.load` 產生標記 1/1，`weights_only=True` 拒絕 callback（0/1），`onnx.load` 加模型檢查也為 0/1。Rust runtime 可移除 Python，應用 crate 的 `src/**/*.rs` 掃描有 0 行命中 `unsafe`；其相依 crate、ORT、CUDA、cuDNN 與 TensorRT 仍有各自的原生程式碼與安全邊界。來源為 [模型載入與記憶體安全量測](deploy-quant.md)、`output/i44/model-load.json` 與 `output/i44/project-unsafe.txt`。

## 正式映像與記憶體（seggpt-rs #9、#10、#14）

API、映像與 CI、記憶體重測分別對應原 seggpt #39、#40、#54。

沿用 seggpt-rs #12 的桌機量測口徑，在 RTX 5070 Ti／WSL2 以同一個 N=1 案例交替量測，取三輪中位數。冷啟動從程序啟動計至首次推論完成，扣除量測握手等待。RSS 峰值為取樣期間觀測值。映像大小為 Docker 本機占用，模型和 engine 由工作區掛載。[正式 runtime 重測](rust-memory.md#正式-runtime-的-44-口徑重測)、`output/i54/official-runtime/{images,medians}.json`

| 部署配置 | 映像（GB） | 冷啟動（s） | 閒置 RSS（MiB） | 觀測峰值 RSS（MiB） | 首次推論（s） |
| --- | ---: | ---: | ---: | ---: | ---: |
| 精簡 Python | 10.579 | 25.90 | 766.2 | 1,476.0 | 15.538 |
| 正式 Rust CUDA | 8.715 | 10.69 | 513.4 | 1,243.6 | 5.516 |
| 正式 Rust TensorRT 預建 EPContext | 5.112 | 3.91 | 758.5 | 772.8 | 0.276 |

seggpt-rs #14 以預設 trim 重驗 CUDA 和 TensorRT，兩條路徑各通過 36/36，最低像素一致率均為 0.99999756。seggpt-rs #9 API 的 instance 與 semantic 共 78 列比對通過，重跑最低像素一致率為 0.999975605，hmbb instance mIoU 為 0.938383046。[Rust 記憶體與冷啟動](rust-memory.md)、[API 對等驗證](rust-api-parity.md)

N=1 與 N=2 的正式外置 engine 合計約 3.05 GB，部署時須匹配目標 GPU 架構與 TensorRT 版本。seggpt-rs #14 的 N=1 配置比較中，EPContext 的端到端中位數為 108.14 ms，傳統 cache 移除 builder 資源後為 103.12 ms。[TensorRT 配置比較與正式 runtime 重測](rust-memory.md)

## 收益歸因

Python 也能透過 ONNX 採用 ORT CUDA 或 TensorRT，並在 session 建立後以 glibc 的 `malloc_trim(0)` 回收 allocator 已釋放但仍駐留的頁面。同為 ORT CUDA FP32 時，N=1 的 Python／Rust `session.run` 中位數相近，分別為 113.43／113.77 ms。穩態推論延遲隨引擎與精度配置而變。Python＋ORT CUDA 的 allocator 配對重測中，原 allocator 的冷啟動為 11.25 s，加 trim 後閒置 RSS 為 552.8 MiB。正式 Rust CUDA 的冷啟動為 10.69 s，使用另一個映像，兩者差距包含映像和函式庫差異。Python＋ORT 的部署映像大小與 CVE 均未量測。[桌機推論延遲](#桌機推論延遲)、[allocator 配對與正式映像重測](rust-memory.md)

Rust 部署可移除 Python runtime 與 pip 依賴，以單一應用執行檔交付，並由 Rust 在應用層提供記憶體安全保證。ORT 與 GPU provider 的原生函式庫仍隨映像交付，模型及 engine 另行掛載。[Rust runtime](rust-runtime.md)、[正式映像重測](rust-memory.md)

## 阻礙與處理

- #35 無法取得舊私有測試圖，改採可重現的 DAVIS val 與 hmbb。Rust 前處理對齊 OpenCV 的 resize 與最近鄰規則，後處理對齊 PyTorch 的截斷、resize 與遮罩閾值。以 golden 與 preproc dump 驗證。[Rust ORT](rust-ort.md)、`output/gh/testset.md`、`output/gh/i36-supervisor-summary-review.md`
- WSL2 的 rootless GPU 路徑使用 `/dev/dxg` 及 WSL 函式庫。原 image 的 TensorRT EP 曾因缺少 `libnvinfer.so.10` 載入失敗，改用 NVIDIA 官方 CUDA 13 TensorRT 10.16.1.11 wheel。Rust 釘版工具鏈存於 workspace cache，停用 CPU EP fallback，另以 ORT profile 驗證 TensorRT 確有節點執行。[Rust ORT](rust-ort.md)、`output/rust-tensorrt/profiles/summary.json`
- 大 N 的 CUDA workspace 壓力以按需擴張 arena 和 cuDNN heuristic 處理。N=8 使用 15 GiB arena 上限並關閉最大 cuDNN workspace。正式量測採交錯排程，以 GPU 閒置、engine 已建好、關閉 profiling 的條件採樣。[Rust ORT](rust-ort.md)
- TensorRT 10.16.1.11 直接建置 N=2 原圖時，舊強型別 FP32 engine 的 6 個案例皆未達標，最低 0.842795。ORT CPU 原圖結果正確，直接執行 engine 與 EPContext 結果相同。修正是在強型別 builder 前對 N=2 先做 ORT CPU `ORT_ENABLE_BASIC`。消融顯示停用常數摺疊仍重現，保留常數摺疊即恢復，具體觸發節點尚未定位。修正後 6 個 N=2 案例皆為 1.0，並加入硬體回歸檢查。[N=2 建置修正](fp16-mixed.md#n2-強型別建置修正)、`output/fp16-mixed/n2-diagnostic/ablation.log`

## 後續與 Jetson 驗收

- **已完成**。[#9 推論 API 對等（原 #39）](https://github.com/ycpss91255-lab/seggpt-rs/issues/9)、[PR #52](https://github.com/ycpss91255-lab/seggpt/pull/52)。涵蓋 instance、semantic、多類別、`class_id`、忽略類別與固定 N 選圖。
- **已完成**。[#10 Rust 映像與 CI（原 #40）](https://github.com/ycpss91255-lab/seggpt-rs/issues/10)、[PR #53](https://github.com/ycpss91255-lab/seggpt/pull/53)。固定 runtime 函式庫組合，建立容器及 CI 驗證。
- **已完成**。[#14 記憶體與冷啟動（原 #54）](https://github.com/ycpss91255-lab/seggpt-rs/issues/14)、[PR #55](https://github.com/ycpss91255-lab/seggpt/pull/55)。預設 trim，支援預建 EPContext，並以正式映像重測。

### Jetson AGX Orin 落地評估

Jetson AGX Orin 已驗證 Rust／ORT CUDA 與 TensorRT FP32。在 A、B 兩組電源與散熱條件下，CUDA 與 TensorRT 對 PyTorch FP32 皆通過 36/36，PyTorch TF32 則各通過 35/36。N=1 使用預設 TensorRT engine 的端到端 p50 比同組 CUDA FP32 低約 22–24%，模組估計每次推論約 32 J（CUDA 約 43 J）。N=2 兩者的暖機後 p50 相近，TensorRT 約 72 J／次，CUDA 約 85 J／次。[Jetson 主矩陣與落地評估](rust-jetson.md#落地評估)

預設 TensorRT builder 的空快取冷啟動約 149–276 s，重用快取約 9–10 s，程序峰值 RSS 約 12 GiB。八個 600 秒持續負載跑次的重複遮罩皆與桌機 FP32 逐像素相同，取樣未觀測到節流警示。全開發板與外接設備耗能未量測。[Jetson 持續負載](rust-jetson.md#持續負載)、[實機驗證 #11](https://github.com/ycpss91255-lab/seggpt-rs/issues/11)、[PR #16](https://github.com/ycpss91255-lab/seggpt-rs/pull/16)、[量測資料 release](https://github.com/ycpss91255-lab/seggpt-rs/releases/tag/data/jetson-orin-20261204)

報告同步紀錄見 [#15](https://github.com/ycpss91255-lab/seggpt-rs/issues/15)。

## 重現

從 repo 根目錄執行。備妥 workspace 資料、模型權重、`seggpt-rust-spike:local` 及容器內 TensorRT 動態函式庫。依 [Rust ORT](rust-ort.md) 設定 `SEGGPT_WORKSPACE`、`SEGGPT_TRT10_LIB_DIR` 與 `ONNX_CHECKOUT`。重跑前保留舊輸出，並確認 GPU 閒置。#35 指令來源為 `output/compare/summary.md`。

```sh
spike() { just -f tools/spike/justfile "$@"; }
spike onnx-test
spike onnx-testset
for n in 1 2 4 8; do spike onnx-export "$n"; done
spike onnx-torch-ref fp32
spike onnx-torch-ref tf32
spike onnx-ort-py
for n in 1 2 4 8; do
  spike onnx-torch-ref fp32 --sweep --n "$n"
  spike onnx-torch-ref tf32 --sweep --n "$n"
  spike onnx-ort-py --sweep --n "$n"
done
spike onnx-compare

just -f rust/justfile test
just -f rust/justfile test-gpu
just -f rust/justfile test-tensorrt
just -f rust/justfile bench "$ONNX_CHECKOUT"
SEGGPT_BENCH_ROUNDS=/ws/output/rust-interleaved just -f rust/justfile compare
```

#48 重現入口見 [混合精度實驗](fp16-mixed.md)。

```sh
mixed() { just -f tools/fp16_mixed/justfile "$@"; }
mixed test
mixed build
mixed torch
for mode in tensorrt tensorrt-fp16 tensorrt-fp16-layernorm strong-fp32 autocast attention-fp32 decoder-fp32 last4-fp32 early-mlp-fp16; do
  mixed trt "$mode"
done
mixed strong-fp32-check
mixed summary torch-autocast tensorrt tensorrt-fp16 tensorrt-fp16-layernorm strong-fp32 autocast attention-fp32 decoder-fp32 last4-fp32 early-mlp-fp16
```

seggpt-rs #12 的完整重現見 [部署與安全量測](deploy-quant.md)。建置及冷啟動 recipe 會產生或運行部署比較用映像，掃描步驟也需要原量測工具環境。用既有產物重新製表的入口如下。

```sh
just deploy-quant-report
```
