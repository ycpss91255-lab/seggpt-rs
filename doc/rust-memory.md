# Rust runtime 的記憶體與冷啟動

## 量測方法

沿用 #44 的 `bike-packing-n1`、FP32 及 `IDLE → RUN → INFER → DONE → EXIT` 邊界。每組三輪，取中位數。冷啟動從容器內程序啟動到第一次推論完成，扣除閒置取樣的等待時間。閒置與峰值 RSS 沿用 `statm`，峰值取推論期間觀察到的最大值。RSS 拆解在選定樣本讀取 `smaps`，再讀 `smaps_rollup` 交叉檢查。讀取在不同時間點完成，推論進行時可能出現數值差異，讀取本身也可能改變實際取樣頻率。輪詢以 10 ms 為等待上限，還會受到讀取成本及排程影響。預建 TensorRT 首次推論約 0.24 s，精簡 Python 約 15.7 s；短區間的瞬時尖峰較容易漏採，表中峰值為觀測值。

匿名頁以 `Anonymous` 計數，包含檔案映射的私有寫入頁。函式庫與模型欄計算其餘駐留頁面。三類之外的頁面保留在「其他」，例如主執行檔、設備與非模型檔案映射。匿名頁的來源無法僅憑 smaps 確定。每個共享函式庫與每輪數值保留在 `output/i54/baseline.json`。

五組使用同一台 RTX 5070 Ti 與 #44 的精簡 Python／Rust 映像。Python＋ORT CUDA 使用既有 spike 映像內獨立的 ORT 1.31.1 環境，停用 TF32，使用與 Rust 相同的 ONNX。Python＋ORT 的 CUDA／cuDNN 來自 spike 映像的 pip NVIDIA 函式庫，Rust 基線使用 `seggpt-i44-rust:local` 的原生函式庫。TensorRT 使用 #44 映像內的 TRT 10，同一輪先由空 cache 建置，再以新程序讀取產出的 engine。

## 五組基線

容量單位為 MiB，各欄分別取三輪中位數。

| 模式 | 取樣點 | 成功輪數 | RSS | 匿名頁 | 函式庫 | 模型映射 | 其他 | rollup RSS |
|---|---|---|---|---|---|---|---|---|
| 精簡 Python | 閒置 | 3 | 767.2 | 434.8 | 260.4 | 0.0 | 76.2 | 771.4 |
| 精簡 Python | 推論峰值 | 3 | 1458.4 | 1029.5 | 351.6 | 0.0 | 82.2 | 1462.6 |
| Python＋ORT CUDA | 閒置 | 3 | 1664.2 | 1385.5 | 202.8 | 0.0 | 79.9 | 1668.2 |
| Python＋ORT CUDA | 推論峰值 | 3 | 1765.5 | 1399.0 | 291.4 | 0.0 | 79.9 | 1770.3 |
| Rust CUDA | 閒置 | 3 | 1623.4 | 1364.5 | 184.3 | 0.0 | 76.8 | 1625.7 |
| Rust CUDA | 推論峰值 | 3 | 1723.4 | 1378.1 | 271.7 | 0.0 | 76.8 | 1726.5 |
| Rust TensorRT（空 cache） | 閒置 | 3 | 7128.2 | 6539.3 | 528.7 | 0.0 | 78.7 | 7123.8 |
| Rust TensorRT（空 cache） | 推論峰值 | 3 | 7130.4 | 6542.2 | 528.9 | 0.0 | 78.7 | 7126.8 |
| Rust TensorRT（有 cache） | 閒置 | 3 | 5667.9 | 5176.7 | 415.2 | 0.0 | 78.8 | 5670.7 |
| Rust TensorRT（有 cache） | 推論峰值 | 3 | 5668.1 | 5176.7 | 415.4 | 0.0 | 78.8 | 5670.9 |

| 模式 | 冷啟動（s） | 首次推論（s） |
|---|---:|---:|
| 精簡 Python | 29.17 | 15.959 |
| Python＋ORT CUDA | 11.97 | 5.560 |
| Rust CUDA | 10.71 | 5.609 |
| Rust TensorRT（空 cache） | 67.34 | 0.345 |
| Rust TensorRT（有 cache） | 19.35 | 0.293 |

**事實**。Rust CUDA 閒置較精簡 Python 高 856.2 MiB，匿名頁多 929.7 MiB，函式庫映射少 76.1 MiB。Python 換成 ORT CUDA 後，閒置 RSS 比 Rust CUDA 再高 40.8 MiB。兩個 ORT CUDA 路徑的閒置匿名頁差 21.0 MiB，CUDA 函式庫主要為 `libcublasLt.so.13` 與 `libcudnn_graph.so.9`。TensorRT 空 cache 的 `libnvinfer.so.10` 約 272.0 MiB，另有約 75.6 MiB 的 sm120 builder resource 映射。有 cache 時匿名頁仍有 5,176.7 MiB。

**推論**。兩個 ORT CUDA 路徑的匿名頁量級相近。相較於 PyTorch，兩者都增加了匿名頁；此組比較同時涉及 runtime、映像與 allocator，無法單獨估計語言的影響。

### Python ORT allocator 配對重測

使用同一個 `seggpt-rust-spike:local` 映像、ONNX、`bike-packing-n1`、FP32 與原取樣邊界。每輪啟動兩個獨立容器，以基準／trim、trim／基準、基準／trim 的順序量三輪。trim 組在 session 載入後、`IDLE` 前以 `ctypes` 呼叫 glibc `malloc_trim(0)`。 [Python ctypes 文件](https://docs.python.org/3/library/ctypes.html) [malloc_trim 手冊](https://www.man7.org/linux/man-pages/man3/malloc_trim.3.html) [glibc malloc 原始碼](https://sourceware.org/git/?p=glibc.git;a=blob;f=malloc/malloc.c;hb=HEAD)

| 模式 | 閒置 RSS MiB | 推論峰值 RSS MiB | 閒置匿名頁 MiB | 冷啟動 s | 首次推論 s |
|---|---:|---:|---:|---:|---:|
| Python＋ORT CUDA，原 allocator 行為 | 1663.8 | 1764.3 | 1386.1 | 11.25 | 5.445 |
| Python＋ORT CUDA，session 後 trim | 552.8 | 1218.3 | 274.8 | 11.53 | 5.703 |

在同一 Python＋ORT 環境，trim 使閒置 RSS 減少 1111.0 MiB，觀測峰值減少 546.0 MiB。Python＋ORT＋trim 與 Rust CUDA＋trim 的剩餘差距包含原生函式庫及映像差異，這組實驗無法將它歸因於語言。原始資料在 `output/i54/python-ort-pair/baseline.json`。

## 方法查證

以下來源由 agy 查找。實驗結果另依逐輪 RSS、36 案例一致率與延遲記錄。

- ORT 的 `SaveInitializedTensors`、session 初始化及 graph initializer 清除是判讀 host 副本的起點。分開測試 `session.use_device_allocator_for_initializers=1` 和 `session.disable_prepacking=1`，分別改變 initializer 分配與權重預打包行為。 [Session 選項](https://github.com/microsoft/onnxruntime/blob/main/include/onnxruntime/core/session/onnxruntime_session_options_config_keys.h) [初始化原始碼](https://github.com/microsoft/onnxruntime/blob/main/onnxruntime/core/framework/session_state_utils.cc) [Graph 原始碼](https://github.com/microsoft/onnxruntime/blob/main/onnxruntime/core/graph/graph.cc)
- 將 N=1 與 N=2 模型權重移至分頁對齊的 external data。分開比較外部權重預設載入，以及附加 `session.use_external_initializer_file_buffers_directly=1` 的載入。以 smaps 驗證持續駐留的模型映射。 [ORT tensor 原始碼](https://github.com/microsoft/onnxruntime/blob/main/onnxruntime/core/framework/tensorprotoutils.cc) [ORT 外部資料問題 #21524](https://github.com/microsoft/onnxruntime/issues/21524)
- 分別測試停用 CPU arena、停用 memory pattern、session 載入後執行 `malloc_trim(0)` 和替代 allocator。這些方法分別改變 ORT 分配策略與程序 allocator 歸還頁面的行為。 [ORT 記憶體文件](https://onnxruntime.ai/docs/performance/tune-performance/memory.html) [BFC arena 原始碼](https://github.com/microsoft/onnxruntime/blob/main/onnxruntime/core/framework/bfc_arena.cc) [ORT RSS 討論 #25325](https://github.com/microsoft/onnxruntime/issues/25325)
- TensorRT 比較傳統 engine cache 與外部參照模式的 EPContext。後者讓執行期直接讀取 context ONNX 與引擎，實際保留的 provider 與 builder 資源以執行期映射及裁剪後能否載入驗證。標準 EP 仍連結完整版 TensorRT 的可能限制，需用映像中的動態依賴確認。 [TensorRT EP 文件](https://onnxruntime.ai/docs/execution-providers/TensorRT-ExecutionProvider.html) [EPContext 設計](https://onnxruntime.ai/docs/execution-providers/EP-Context-Design.html) [ORT TensorRT EP 原始碼](https://github.com/microsoft/onnxruntime/blob/main/onnxruntime/core/providers/tensorrt/tensorrt_execution_provider.cc) [Lean runtime 討論 #23082](https://github.com/microsoft/onnxruntime/issues/23082) [NVIDIA 版本相容文件](https://docs.nvidia.com/deeplearning/tensorrt/latest/deployment-guide/version-compatibility.html)

## CUDA 設定實驗

每組 RSS 與冷啟動均為三輪中位數。每案先暖機三次，再量十次。表內純推論與端到端延遲的統計先取逐案中位數，再以 N=1 或 N=2 分組取中位數。一致率使用各案對 PyTorch FP32 的像素一致率，門檻為 0.999。每次實驗的原始 RSS、逐案結果與延遲已保留在 `output/i54/<設定>/`。

| 設定 | 閒置 MiB | 峰值 MiB | 冷啟動 s | 一致率達標 | 最差一致率 | N=1 純推論／端到端 ms | N=2 純推論／端到端 ms |
|---|---|---|---|---|---|---|---|
| cuda-baseline | 1623.4 | 1710.4 | 10.02 | 36/36 | 0.99999756 | 122.51／131.71 | 245.11／259.75 |
| cuda-device-initializers | 1623.3 | 1710.1 | 10.79 | 36/36 | 0.99999756 | 126.96／136.41 | 258.01／272.87 |
| cuda-external-direct | 540.2 | 1143.8 | 8.03 | 36/36 | 0.99999756 | 120.50／129.63 | 243.01／256.92 |
| cuda-external-mmap | 539.7 | 1144.0 | 8.90 | 36/36 | 0.99999756 | 120.72／130.08 | 242.20／257.53 |
| cuda-jemalloc | 554.8 | 1094.2 | 11.66 | 36/36 | 0.99999756 | 120.95／131.94 | 239.98／268.92 |
| cuda-no-cpu-arena | 1622.6 | 1709.8 | 9.70 | 36/36 | 0.99999756 | 125.85／134.97 | 233.80／248.05 |
| cuda-no-memory-pattern | 1622.8 | 1709.3 | 9.41 | 36/36 | 0.99999756 | 116.89／125.81 | 233.44／247.85 |
| cuda-no-prepacking | 1623.8 | 1710.3 | 9.81 | 36/36 | 0.99999756 | 127.08／136.60 | 255.39／271.03 |
| cuda-no-trt | 1627.8 | 1715.5 | 9.72 | 36/36 | 0.99999756 | 119.88／129.00 | 238.83／253.27 |
| cuda-trim | 512.6 | 1196.9 | 9.94 | 36/36 | 0.99999756 | 122.09／131.11 | 250.58／265.41 |

**事實**。關閉 CPU arena、memory pattern 或 prepacking，及改用裝置 allocator 存放 initializer，閒置 RSS 的最大降幅只有 0.8 MiB。呼叫 `malloc_trim(0)` 後，閒置匿名頁由 1,364.5 降至 252.8 MiB，減少 1,111.7 MiB。外部權重方案的閒置 RSS 約 540 MiB，推論峰值約 1,144 MiB。已選定的閒置及峰值樣本中，模型映射駐留頁均為 0 MiB。

**推論**。能被 `malloc_trim(0)` 回收的絕大多數差額對應 allocator 已釋放但仍駐留的頁面。外部權重也能降低初始化後的匿名駐留頁，兩個取樣點沒有觀察到常駐的模型檔映射。這兩個時點的結果無法量到載入過程曾映射的頁面，也無法在來源相同的匿名頁中識別每一個配置。

N=2 初測的端到端中位數由 259.75 升至 265.41 ms。之後取六個 N=2 案例，交替執行 baseline／trim 三對，端到端中位數依序為 252.69／252.71、252.91／251.84、253.17／253.26 ms，三對中位數為 252.91／252.71 ms。純推論為 238.93／238.89 ms。Linux glibc 的 Rust CLI 與 `SegGpt` API 因此於 session 載入後預設回收暫存頁。用 `SEGGPT_MEMORY_EXPERIMENT=baseline` 可重現原始 allocator 行為。重測產物位於 `output/i54/retest-n2/`。 [CUDA N=2 交替重測腳本](../tools/rust_memory/retest-n2.sh)

jemalloc 對照保留 `libjemalloc.so.2` 的映射，峰值降至 1,094.2 MiB，冷啟動升至 11.66 s。CUDA-only 對照移除可見的 TensorRT EP 與 TRT 函式庫後，閒置／峰值為 1,627.8／1,715.5 MiB。此組驗證 CUDA 路徑可不提供 TRT，映像大小則使用下節實體排除檔案的重建版本。

另外用隔離的 `seggpt-i54-strace:local` 追蹤 N=1 載入，外部權重預設及 `external-direct` 各有 51 次成功的 `mmap`，皆對應 `seggpt_n1.onnx.data`。例如一筆以 `MAP_PRIVATE` 映射 802,816 bytes，offset 為 `0x57d000`。閒置快照和載入期間的 syscall 對應不同時間點。原始證據在 `output/i54/external-trace-*.log`。 [追蹤腳本](../tools/rust_memory/external-trace.sh) [診斷 Dockerfile](../tools/rust_memory/docker/Strace.Dockerfile)

## TensorRT 預建與執行期裁剪

N=1 和 N=2 各離線建置一個 TRT 10.16 engine，兩個 engine 分別為 1,520,164,940 與 1,527,004,764 bytes。從 GPU preflight 檔案寫入至第二個 context 落盤約 120 s，涵蓋容器啟動與兩次離線建置。部署專用映像需由保留 builder 資源的環境先建立 engine，載入端須符合產出的 GPU 架構及 TensorRT 版本。EPContext 各 709 bytes，透過 `engines/` 相對路徑載入。第一次嘗試中，Python provider 要求布林值為 `True`，而 ORT 回報外部引擎 cache 需使用相對路徑。已保留兩種錯誤，以及命中 engine cache 時未重產 context 的紀錄。改用新的相對 cache 重新離線建置後得到可重複載入的 context。原始記錄在 `output/i54/epcontext-prebuild*.log`。

| 設定 | 閒置 MiB | 峰值 MiB | 冷啟動 s | 一致率達標 | 最差一致率 | N=1 純推論／端到端 ms | N=2 純推論／端到端 ms |
|---|---|---|---|---|---|---|---|
| trt-cache-no-builder | 5675.2 | 5675.4 | 19.41 | 36/36 | 0.99999756 | 94.36／103.12 | 190.25／203.95 |
| trt-cache-trim | 2433.7 | 2448.5 | 19.07 | 36/36 | 0.99999756 | 94.46／103.51 | 190.21／204.66 |
| trt-context | 759.0 | 770.5 | 3.47 | 36/36 | 0.99999756 | 94.07／108.14 | 189.76／215.85 |
| trt-context-no-builder | 760.1 | 771.6 | 3.35 | 36/36 | 0.99999756 | 94.46／108.82 | 189.98／216.29 |
| trt-context-only | — | — | — | 0/36 | — | — | — |
| trt-context-trim | 749.6 | 766.9 | 3.28 | 36/36 | 0.99999756 | 94.46／109.65 | 190.30／216.05 |
| trt-context-trt-registration | 671.2 | 767.7 | 3.56 | 36/36 | 0.99999756 | 94.29／108.67 | 189.90／215.57 |

**事實**。傳統 engine cache 保留原始 ONNX 的 session 載入流程。對它執行 trim，閒置 RSS 由基線 5,667.9 降至 2,433.7 MiB，冷啟動仍為 19.07 s。EPContext 冷啟動為 3.47 s，閒置 RSS 759.0 MiB；加上 trim 時分別為 3.28 s 與 749.6 MiB。兩個預建模式都通過 36/36。移除 builder 資源後，傳統 cache 仍可重用；EPContext 也通過 36/36，冷啟動為 3.35 s。

**事實**。只註冊 TensorRT 並保留 CUDA EP 檔案時，冷啟動 3.56 s，閒置 RSS 671.2 MiB，36/36。移除 CUDA EP 檔案後建立 session 失敗，故沒有可比的 RSS、延遲或推論結果。三輪的原始錯誤都包含 `GetProviderInfo_CUDA() CUDA Provider not available, can't get interface for it`。WSL 驅動掛載下的 `ldd` 也確認標準 TRT provider 連結完整版 `libnvinfer.so.10`、`libnvonnxparser.so.10` 與 `libcudnn.so.9`。實測的裁剪保留這些 runtime 檔案。 [ORT provider 橋接原始碼](https://github.com/microsoft/onnxruntime/blob/main/onnxruntime/core/session/provider_bridge_ort.cc) [ORT TensorRT provider 組態](https://github.com/microsoft/onnxruntime/blob/main/cmake/onnxruntime_providers_tensorrt.cmake) [Lean runtime 討論](https://github.com/microsoft/onnxruntime/issues/23082)

**推論**。傳統 cache 命中後的 RSS 大幅高於 context，符合執行期仍處理原始 ONNX 的差異。只註冊 TensorRT 且保留 CUDA EP 檔案能正常推論，顯示 CUDA 共享庫依賴與是否在 session 註冊 CUDA fallback 是兩個獨立條件。

N=1 端到端中位數為 EPContext 108.14 ms、傳統 cache 無 builder 資源 103.12 ms；若兩組皆移除 builder 資源，EPContext 為 108.82 ms。六個 N=2 案例另在同一個無 builder 資源映像，以交替順序比較傳統 cache 和 EPContext。三對端到端中位數為 218.55／235.36、219.19／231.33、221.96／236.99 ms，三對中位數為 219.19／235.36 ms（+16.17 ms）。純推論為 204.51／205.74 ms（+1.23 ms）。按每次推論扣除 `session.run` 再彙整，session 外的中位數為 13.95／27.25 ms。這組預建配置仍有 N=2 端到端延遲取捨，額外時間主要落在準備、資料取出及後處理共用的計時區間。原始資料在 `output/i54/retest-trt-n2/`。 [TensorRT N=2 交替重測腳本](../tools/rust_memory/retest-trt-n2.sh)

## #53 與 #44 映像差額

從 PR #53 的 head `461a4fa450a149f39cfd9c27eef26f484c9fd088` 讀取 Dockerfile。用 `docker image inspect` 量本機占用、`docker history` 查新增圖層，再從未啟動的暫存容器列出 `/opt` 的檔案與實際位元組。原始清單在 `output/i54/pr53-*` 與 `output/i54/i44-rust-*`。 [映像盤點腳本](../tools/rust_memory/image-inventory.sh) [PR #53](https://github.com/ycpss91255-lab/seggpt/pull/53)

| 項目（十進位 GB） | #44 Rust | #53 Rust | #53 − #44 |
|---|---:|---:|---:|
| Docker 本機占用 | 6.149 | 12.317 | +6.168 |
| CUDA／cuDNN 檔案 | 2.160 | 2.093 | −0.067 |
| 其中 cuDNN | 0.940 | 0.873 | −0.067 |
| ORT 檔案 | 0.314 | 0.314 | 0.000 |
| TensorRT 檔案 | 1.214 | 4.517 | +3.303 |
| 其中 Linux builder 資源 | 0.502 | 1.902 | +1.400 |
| 其中 Windows builder 資源 | 0.000 | 1.903 | +1.903 |
| 原生函式庫檔案合計 | 3.689 | 6.925 | +3.236 |

**事實**。#53 的 `COPY /native/ /opt/seggpt/` 層為 6.92 GB，#44 分開複製 ORT、CUDA 與 TensorRT。兩個映像的 `libnvinfer.so.10`、`libnvinfer_plugin.so.10`、`libnvonnxparser.so.10` 位元組數相同。#44 的 Linux builder 保留 PTX 和 sm120。#53 再帶入 sm75、sm80、sm86、sm89、sm90、sm100，以及八個以 `libnvinfer_builder_resource_win` 開頭的檔案。映像內的 `/usr/bin`、`/usr/local/bin` 清單未見 Cargo、rustc、gcc、cmake 或 pip，#53 的兩個發布執行檔圖層約 2.85 MB。精簡 Python 的 Docker 本機占用為 10.579 GB。

## #53 瘦身候選驗收

用相同的 #53 映像作檔案來源，分別建立保留 Linux builder 資源，以及供預建 engine 使用的版本。最後 stage 只複製篩選後的檔案系統，因此移除資源的位元組也離開發布圖層。映像大小沿用 #44 的掛載模型口徑，ONNX 與預建 engine 留在工作區。 [Docker 多階段建置](https://docs.docker.com/build/building/multi-stage/) [TensorRT 安裝文件](https://docs.nvidia.com/deeplearning/tensorrt/latest/installing-tensorrt/installing.html)

| 映像 | Docker 本機占用（GB） | TRT builder 資源 | hmbb mIoU | 發布 CLI 的 36 案例 |
|---|---:|---|---:|---|
| 精簡 Python（#44） | 10.579 | — | — | PyTorch FP32 參考 |
| #53 原始 Rust | 12.317 | Linux 八個、Windows 八個 | 0.938383046 | 見 #53 |
| `seggpt-i54-pr53-linux:local` | 8.715 | Linux 八個 | 0.938383046 | CUDA 36/36 |
| `seggpt-i54-pr53-prebuilt:local` | 5.113 | 0 個 | 0.938383046 | CUDA 36/36，TensorRT EPContext 36/36 |

候選映像發布 CLI 的逐案最差像素一致率均為 0.99999756。hmbb 冒煙使用 #53 的 `seggpt-infer`、已匯出的 API 模型和 repo 預期遮罩。此表的 36 案例使用 #53 映像內的 `/usr/local/bin/seggpt_rs`，該版本尚未啟用 trim 預設，並逐案對同一份 PyTorch FP32。掛載 WSL 驅動後，兩個候選的 CUDA／TensorRT provider 的 `ldd` 相依都能解析；預建候選的 TRT 目錄只含 `libnvinfer.so.10`、`libnvinfer_plugin.so.10` 和 `libnvonnxparser.so.10`。完整紀錄在 `output/i54/pr53-linux/`、`output/i54/pr53-prebuilt/` 與 `output/i54/pr53-prebuilt-trt/`。 [候選映像 Dockerfile](../tools/rust_memory/docker/Pr53.Dockerfile) [映像驗收腳本](../tools/rust_memory/check-pr53-images.sh)

## 正式 runtime 的 #44 口徑重測

正式 CUDA 與 TensorRT 都直接執行 #40 映像內的 `/usr/local/bin/seggpt-infer`，使用 #39 的 API instance 模型及 Linux glibc 的 trim 預設。TensorRT 使用 `--tensorrt-context`、由相同 Dockerfile 以 `TRT_BUILDER_RESOURCES=prebuilt` 建置。模型與 engine 掛載自工作區。

以 `bike-packing-n1` 交替量測三輪並取中位數，沿用 #44 `/proc/<pid>/statm` 的閒置與首次推論觀測峰值邊界。冷啟動從程序啟動計至首次推論完成，扣除量測握手暫停。原始資料、映像 ID 與 bytes 分別在 `output/i54/official-runtime/runtime.json`、`images.json`，中位數在 `medians.json`。

| 部署配置 | 映像 GB | 冷啟動 s | 閒置 RSS MiB | 觀測峰值 RSS MiB | 首次推論 s |
|---|---:|---:|---:|---:|---:|
| 精簡 Python | 10.579 | 25.90 | 766.2 | 1,476.0 | 15.538 |
| 正式 Rust CUDA | 8.715 | 10.69 | 513.4 | 1,243.6 | 5.516 |
| 正式 Rust TensorRT 預建 EPContext | 5.112 | 3.91 | 758.5 | 772.8 | 0.276 |

正式 N1、N2 的 context 各 715 bytes，外置 engine 分別為 1,520,097,484 與 1,527,058,580 bytes。從 GPU preflight 至第二個 context 落盤約 131 秒。引擎大小依 #44 掛載模型口徑未計入映像。紀錄在 `output/i54/official-epcontext-prebuild.log`。

此工作負載下兩種 Rust 部署的映像、冷啟動與觀測 RSS 均低於同輪精簡 Python。預建 TensorRT 的閒置 RSS 高於 CUDA，首次推論與觀測峰值較低。配置同時變更了執行階段、函式庫與 allocator，表內差距無法單獨歸因於語言。

## #53 瘦身候選的 #44 口徑重測

2026-12-03 至 04 日（臺北時間）於 WSL2、RTX 5070 Ti 16 GiB、Linux amd64 量測。下表保留 #44 的原始 `statm` 取樣與計時邊界，各取三輪中位數。精簡 Python 使用 #44 映像。兩個 Rust 候選使用各自瘦身後的原生函式庫。映像大小取自候選映像，冷啟動與 RSS 改以本分支的 worker 覆蓋入口量測。另以本分支的 `bin/seggpt_rs` 驗證 trim 預設，CUDA 與 TensorRT 各通過 36/36，最差一致率均為 0.99999756，結果分別在 `output/i54/default-cuda/` 和 `output/i54/default-trt/`。已重跑 `just rust-memory-build`，於容器編譯並在主機產出 `output/i54/bin/rust_memory`、`output/i54/bin/seggpt_rs`。

| 部署配置 | 計時與 RSS 的執行檔 | 映像 GB | 冷啟動 s | 閒置 RSS MiB | 觀測峰值 RSS MiB | Trivy 可辨識套件的唯一 CVE |
|---|---|---:|---:|---:|---:|---:|
| 精簡 Python | 映像原入口 | 10.579 | 26.46 | 767.9 | 1,463.5 | 246 |
| Rust CUDA，Linux builder 映像 | 主機掛載的 `bin/rust_memory` | 8.715 | 10.95 | 508.5 | 1,212.8 | 24 |
| Rust TensorRT，預建引擎專用映像 | 主機掛載的 `bin/rust_memory` | 5.113 | 3.98 | 728.3 | 744.8 | 24 |

Trivy 使用 #44 同一個 2026-12-02 19:16:36 UTC 快照，沿用 #44 的唯一公告統計。精簡 Python 共有 264 筆公告，涵蓋 OS 與語言套件。兩個 Rust 候選和 #53 原始映像各 24 筆，medium 21 筆、low 3 筆，來源為 OS 套件。Rust 映像手動複製的 CUDA、cuDNN、TensorRT 與 ORT 二進位缺少套件中繼資料，Trivy 無法將它們納入此套件統計。兩組計數的可辨識範圍不同，數字不代表整個映像的漏洞總數。本分支 lockfile 另外以相同的 RustSec 快照 `95ffa3a6ea9f8b8b614bc6c85eff2937f9cc758b` 重掃，結果為 0 筆漏洞及一筆 `pin-project-lite 0.2.18` yanked 警告。原始資料在 `output/i54/deployment/` 與 `output/i54/cargo-audit.json`。

**結論**。候選 Rust 映像較小，各自候選映像搭配掛載的 Rust worker 時，冷啟動、閒置與觀測峰值 RSS 均低於精簡 Python。CVE 計數限於可辨識套件。TensorRT 的結果取自離線預建 EPContext；傳統 cache 加 trim 的閒置 RSS 仍為 2,433.7 MiB，空 cache 基線冷啟動仍為 67.34 s。EPContext 的 N=2 端到端延遲在交替重測高出 16.17 ms，純推論高出 1.23 ms，這部分仍有取捨。Jetson Orin 的共享記憶體壓力、冷啟動和本機引擎結果留待實機量測。 [#41 實機項目](https://github.com/ycpss91255-lab/seggpt/issues/41#issuecomment-7382933801)

#39 的 API GPU 驗證以 `bash tools/rust_memory/api-gpu-check.sh` 使用未覆寫的 glibc 預設重跑，`api_golden_gpu` 通過。Instance 和 semantic 共 78 列案例，最低像素一致率 0.999975605，hmbb instance mIoU 為 0.938383046。指令實際在容器執行 `cargo test --manifest-path rust/seggpt_rs/Cargo.toml --locked --offline --release --test api_gpu -- --ignored --nocapture`。原始紀錄在 `output/i54/review-api.C5Szfuqc/api-gpu.log`，保留了 #39 原輸入與原報告。 [API GPU 驗證腳本](../tools/rust_memory/api-gpu-check.sh)


## 重現

在 repo 根目錄執行。需要 #44 的 Rust 映像、#53 原始 runtime 映像，以及工作區內的案例、PyTorch FP32 結果和 ONNX 模型。新產生的 engine 位於工作區 `.cache/i54/`，量測產物位於 `output/i54/`。首次預建以新的 engine cache 起跑，以便 ORT 寫出 EPContext。

```sh
just rust-memory-baseline
just rust-memory-summary
just rust-memory-build
just rust-memory-prebuild
bash tools/rust_memory/check-pr53-images.sh
just rust-memory-experiment-summary
just rust-memory-scan rust-cuda seggpt-i54-pr53-linux:local
just rust-memory-scan rust-tensorrt seggpt-i54-pr53-prebuilt:local
```

正式映像由同一份 [rust/Dockerfile](../rust/Dockerfile) 建置。先準備 #39 的 `output/i39/models/instance_n{1,2}.onnx`及含 ORT 工具的映像。以下標籤與本次實測一致。

```sh
docker tag seggpt-rust-spike:local seggpt-i54-toolchain:local
docker build --target runtime -t seggpt-i54-runtime:local rust
docker build --target runtime --build-arg TRT_BUILDER_RESOURCES=prebuilt -t seggpt-i54-runtime-prebuilt:local rust
bash tools/rust_memory/prebuild.sh --official
just rust-memory-deployment
bash tools/rust_memory/official-runtime-check.sh
```
