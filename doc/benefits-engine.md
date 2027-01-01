# 推論引擎與載入策略的貢獻

## Jetson AGX Orin：TensorRT 10 與 11（#47，2027-01-01）

**結論**
- 同一份 ONNX 以 FP32 推論，TensorRT 11.4.0 的 p50 延遲比 10.16.1 少 31–32%，N=1/2/4/8 都一致。
- 11.4.0 的平均功耗高 18–22%，但每次推論更快完成，J/inference 少 16–20%。
- 建置時間少 10–16%，engine 大小相同，執行時的 device memory 多 11%。
- N=8 在兩版都能建置。能不能建取決於 workspace 上限，和 TensorRT 是 10 或 11 無關。

**適用條件**：JetPack 7.2.2 的 Jetson AGX Orin、MAXN、`trtexec` 直接執行 engine、FP32 並關閉 TF32。這是引擎本身的差異，和 Python 或 Rust 無關。經由 ONNX Runtime 使用 TensorRT 11 需要另外建置 provider，本次沒有測。

### 環境

| | TensorRT 10 | TensorRT 11 |
| --- | --- | --- |
| NGC 映像 | `tensorrt:26.05-py3` | `tensorrt:26.10-py3` |
| TensorRT | 10.16.1 | 11.4.0 |
| CUDA | 13.2.1 | 13.4 |

- 10.14.1（`26.01-py3`）在這台機器上不能用，會回報 `Target GPU SM 87 is not supported by this TensorRT release`。[10.16.1](https://docs.nvidia.com/deeplearning/tensorrt/10.x.x/getting-started/release-notes-10/10.16.1.html) 才在 ARM SBSA 版加入 Orin iGPU 支援。
- 兩個映像的 CUDA 版本不同，因此結果是整個容器堆疊的差異，無法只歸因於 TensorRT。
- 兩版明確設定相同的條件：強型別、spin-wait 開啟、CUDA Graph 關閉、計入 H2D／D2H、builder optimization level 3。`trtexec` 11 的預設值和 10 不同，直接比預設值並不公平。
- governor 為 schedutil，不鎖頻，不清檔案快取。

### 推論延遲與能耗

每格 3 個獨立程序，兩版交替執行，暖機 30 秒後每個程序至少 100 筆。延遲由 H2D 開始計到 D2H 結束。

| N | TRT 10.16.1 p50／p90／p99（ms） | TRT 11.4.0 p50／p90／p99（ms） | p50 差異 | 功耗 10／11（W） | J/inference 10／11 | J/inference 差異 |
| --- | --- | --- | ---: | ---: | ---: | ---: |
| 1 | 765.3／765.6／765.8 | 528.5／528.7／528.8 | −30.9% | 49.1／60.0 | 37.9／32.0 | −15.7% |
| 2 | 1504.8／1505.4／1505.9 | 1033.2／1034.2／1035.5 | −31.3% | 49.5／59.6 | 75.2／62.1 | −17.3% |
| 4 | 2983.4／2984.7／2986.4 | 2029.3／2030.6／2032.0 | −32.0% | 49.5／58.4 | 149.0／119.6 | −19.7% |
| 8 | 5952.9／5955.1／5958.2 | 4051.2／4053.5／4061.4 | −31.9% | 49.2／58.9 | 296.0／240.7 | −18.7% |

- 同一格三個程序的 p50 相差不到 0.3%，遠小於兩版的差距。
- 執行時的 device memory：N=1／2／4／8 在 10.16.1 為 842／1,681／3,327／6,667 MiB，在 11.4.0 為 931／1,858／3,682／7,368 MiB。
- 功耗是 `VDD_GPU_SOC`、`VDD_CPU_CV`、`VIN_SYS_5V0` 三軌相加的模組估計。這台機器的 tegrastats 沒有 `VDD_IN`。

### N=1 持續負載 600 秒

每版 2 次，順序為 10→11→11→10。

| | TRT 10.16.1 | TRT 11.4.0 |
| --- | ---: | ---: |
| p50／p99（ms） | 765.2／765.6 | 528.4／529.1 |
| 首尾 120 秒的 p50 變化 | 0.03 ms 以內 | 0.02 ms 以內 |
| 功耗（W） | 49.3 | 60.2 |
| J/inference | 37.7 | 31.8 |
| Tj 最高（°C） | 72.3 | 76.0 |

兩版都沒有隨時間變慢，GPU 時脈全程維持 1300.5 MHz。

### 建置

每格 3 次，兩版交替，不設 workspace 上限，24 次全部成功。

| N | TRT 10.16.1（s） | TRT 11.4.0（s） | 差異 | TensorRT 回報的 GPU 配置峰值（兩版相同） |
| --- | ---: | ---: | ---: | ---: |
| 1 | 115.1 | 99.3 | −13.7% | 1,418 MiB |
| 2 | 196.5 | 164.9 | −16.1% | 1,418 MiB |
| 4 | 350.9 | 295.2 | −15.9% | 2,445 MiB |
| 8 | 629.5 | 564.0 | −10.4% | 4,888 MiB |

engine 大小在兩版與各個 N 都約 1,416 MiB。

**N=8 與 workspace 上限**：另外以 2 GiB 上限各建一次，這也是 `seggpt_rs` 在 Jetson 上的設定。N=1/2/4 兩版都成功，N=8 兩版都失敗，失敗的節點和需求量也相同：

```text
UNSUPPORTED_STATE: Skipping tactic 0 due to insufficient memory on requested size of 3626295296
Could not find any implementation for node {ForeignNode[/model/Flatten_output_0.../model/Reshape_2]}
```

需要 N=8 時，應調高 workspace 上限，升級到 TensorRT 11 並不能解決。

#35 在 JetPack 6、TensorRT 10.3 上給到 16 GiB workspace 仍建不出 N=8，和這次的原因不同。平台、CUDA 與 TensorRT 小版本同時改變，無法把改善歸給其中一項。

### 確認加速不是來自降低精度

- 以同一份固定輸入比較 N=1 的輸出，兩版 FP32 的平均絕對差為 2.0e-7，最大 1.0e-5，後者是 `trtexec` 匯出的小數位數上限。
- 同一版本的 FP32 與 TF32 平均絕對差為 1.1e-5，約為前者的 55 倍。11.4.0 確實以 FP32 執行。

開啟 TF32 的 N=1 對照，每版 3 個程序：

| | TRT 10.16.1 | TRT 11.4.0 | 差異 |
| --- | ---: | ---: | ---: |
| p50（ms） | 506.6 | 266.3 | −47.4% |
| J/inference | 23.6 | 16.3 | −30.8% |

TF32 執行時 `oc3` 過流計數持續增加，每個程序 1,913–3,067 次。硬體可能因此短暫降頻，這組延遲只代表這台機器當時的供電條件。

### 量測限制

- FP32 的 24 個延遲程序中有 6 個出現 `oc3` 過流計數，各 1–40 次；4 次持續負載中有 1 次出現 2 次。這些程序的 p50 和同組其他程序一致，沒有看到影響。建置期間沒有過流。
- 所有格子的 throttle-alert 都沒有觸發，Tj 最高 76.0°C。
- GPU 時脈每 500 ms 取樣一次，更短的降頻不會反映在時脈欄位。
- 輸入是隨機值，本節不評估遮罩品質。

### 原始資料與重現

- [data release](https://github.com/ycpss91255-lab/seggpt-rs/releases/tag/data/i47-trt10-vs-11-20270101)：68 格的 `trtexec` log、逐筆延遲、500 ms 板上訊號與彙整結果。N=8 失敗的完整 verbose log 在 `limited-n8-*`。
- [量測工具](../tools/trt_compare/README.md)
- [TensorRT 11 更新內容與來源](https://github.com/ycpss91255-lab/seggpt-rs/issues/47#issuecomment-8268881124)
- ONNX 的 SHA-256 見 [#46](https://github.com/ycpss91255-lab/seggpt-rs/issues/46#issuecomment-8269233155)。
