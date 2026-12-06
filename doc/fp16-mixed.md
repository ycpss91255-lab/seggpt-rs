# SegGPT 的 TensorRT FP16 與混合精度

## 結論

建議部署維持 **ORT TensorRT EP FP32**，並將 `early-mlp-fp16` 列為 RTX 5070 Ti／WSL2 上的可選混合配置。它是本輪唯一通過 36/36 案例一致率 ≥ 0.999 的 TensorRT 混合配置。最低一致率 0.999114，距門檻僅 0.000114，餘裕小。

`early-mlp-fp16` 的 N=1 端到端中位數為 96.39 ms，較同路徑 FP32 的 108.71 ms 低 11.3%，較 ORT TensorRT EP FP32 的 100.61 ms 僅低 4.2%，較原先 105 ms 基準低 8.2%。N=2 為 188.78 ms，較兩條 FP32 路徑分別低 12.1% 和 5.1%。相對現行 ORT EP FP32 的差距屬邊際增益，本輪沒有混合配置同時滿足精度門檻與明顯快於部署基準的目標。Jetson AGX Orin 需實機量測。 [#41 實機驗證](https://github.com/ycpss91255-lab/seggpt/issues/41)

修正後 `strong-fp32` 達 36/36，五組混合精度的六個 N=2 案例均達標。其餘四組混合配置都只有 34/36，各差兩個 N=1 案例。下表的差距以 0.999 減去最低一致率計算。

| 配置 | 達標 | 最低一致率 | 距 0.999 |
|---|---:|---:|---:|
| autocast | 34/36 | 0.995968 | 0.003032 |
| attention-fp32 | 34/36 | 0.993901 | 0.005099 |
| decoder-fp32 | 34/36 | 0.993889 | 0.005111 |
| last4-fp32 | 34/36 | 0.993970 | 0.005030 |

PyTorch autocast 達 36/36，最低 0.999517，其計時範圍詳見量測方法。

## 結果

| 配置 | N | 最低一致率（全測試集） | 達標（全測試集） | 端到端 ms（p10 / p90） | Session ms（p10 / p90） | Engine 建置 s |
|---|---:|---:|---:|---:|---:|---:|
| torch-autocast | 1 | 0.999517 | 36/36 | 95.54 (93.19 / 110.92) | 94.85 (92.66 / 110.29) | — |
| torch-autocast | 2 | 0.999517 | 36/36 | 163.65 (161.47 / 165.88) | 163.04 (160.89 / 165.22) | — |
| tensorrt | 1 | 0.999998 | 36/36 | 100.61 (99.94 / 101.79) | 91.93 (91.59 / 92.57) | 45.40 |
| tensorrt | 2 | 0.999998 | 36/36 | 198.98 (197.67 / 201.34) | 184.60 (184.14 / 185.54) | 51.76 |
| tensorrt-fp16 | 1 | 0.050759 | 0/36 | 51.99 (51.40 / 52.94) | 43.59 (43.31 / 44.10) | 52.98 |
| tensorrt-fp16 | 2 | 0.050759 | 0/36 | 97.72 (96.96 / 99.45) | 84.40 (84.08 / 85.43) | 53.14 |
| tensorrt-fp16-layernorm | 1 | 0.753906 | 0/36 | 51.50 (50.93 / 52.25) | 43.19 (42.90 / 43.66) | 49.72 |
| tensorrt-fp16-layernorm | 2 | 0.753906 | 0/36 | 98.27 (97.42 / 99.46) | 84.76 (84.24 / 85.49) | 51.76 |
| strong-fp32 | 1 | 0.999998 | 36/36 | 108.71 (107.48 / 110.79) | 92.43 (92.06 / 92.97) | 49.70 |
| strong-fp32 | 2 | 0.999998 | 36/36 | 214.80 (212.37 / 218.53) | 185.96 (184.96 / 186.81) | 55.30 |
| autocast | 1 | 0.995968 | 34/36 | 62.19 (61.35 / 63.53) | 47.59 (47.37 / 48.08) | 64.61 |
| autocast | 2 | 0.995968 | 34/36 | 118.12 (117.42 / 119.14) | 93.84 (93.61 / 94.23) | 75.60 |
| attention-fp32 | 1 | 0.993901 | 34/36 | 54.75 (53.69 / 57.01) | 39.43 (39.19 / 39.83) | 72.56 |
| attention-fp32 | 2 | 0.993901 | 34/36 | 103.38 (101.75 / 106.81) | 77.62 (77.04 / 78.60) | 69.68 |
| decoder-fp32 | 1 | 0.993889 | 34/36 | 61.92 (60.89 / 64.21) | 46.20 (45.87 / 46.77) | 57.09 |
| decoder-fp32 | 2 | 0.993889 | 34/36 | 116.82 (115.79 / 121.07) | 90.41 (90.01 / 91.23) | 75.46 |
| last4-fp32 | 1 | 0.993970 | 34/36 | 68.10 (67.27 / 69.22) | 52.78 (52.49 / 53.25) | 66.31 |
| last4-fp32 | 2 | 0.993970 | 34/36 | 128.45 (127.79 / 129.96) | 103.93 (103.75 / 104.39) | 81.04 |
| early-mlp-fp16 | 1 | 0.999114 | 36/36 | 96.39 (95.54 / 97.50) | 82.07 (81.82 / 82.65) | 55.83 |
| early-mlp-fp16 | 2 | 0.999114 | 36/36 | 188.78 (187.59 / 190.55) | 163.93 (163.57 / 164.89) | 60.79 |

### 混合配置的端到端中位數差距

下表為混合配置減去對照組的中位數（ms），負值表示延遲較低。ORT TensorRT EP FP32 和 PyTorch 的建置及推論流程未受本次修正影響，沿用前一輪同平台的對照數據。

| 配置 | N=1 對 strong-fp32 | N=1 對 ORT EP FP32 | N=2 對 strong-fp32 | N=2 對 ORT EP FP32 |
|---|---:|---:|---:|---:|
| autocast | -46.52 | -38.42 | -96.68 | -80.86 |
| attention-fp32 | -53.96 | -45.85 | -111.43 | -95.60 |
| decoder-fp32 | -46.78 | -38.68 | -97.98 | -82.15 |
| last4-fp32 | -40.61 | -32.50 | -86.35 | -70.53 |
| early-mlp-fp16 | -12.32 | -4.22 | -26.03 | -10.20 |

## TensorRT engine 精度查核

`layer-info-n{1,2}.json` 保留 IEngineInspector 原始逐層 JSON，另列 engine 的 profiling 詳細度及輸入輸出型別。`layer-audit-n{1,2}.json` 以 ONNX metadata 對應指定算子、記下實際層名稱及可見精度。FP16／FP32 層數依可見的浮點輸入輸出格式計算。兩種精度都出現時列為混合。無浮點格式資料時列為未知。

自建 engine 使用 `DETAILED`，可查核張量格式與 tactic。融合層可顯示邊界格式，內部算子與累加器的精度仍可能無法逐一判定。以 `early-mlp-fp16` 的 N=2 為例，`/model/blocks.0/mlp/fc1/MatMul/MatMulAddFusion` 對應一個標為 `fusion` 的執行層，可見張量格式皆為 `Half`，GEMM tactic 名稱含 `f16f16`。這是指定精度在執行 engine 中可觀察的證據。

`autocast` 的 N=1 engine 中，decoder 的 `/model/decoder_pred/decoder_pred.1/Pow` 與前後 Cast、通道平均等算子融合進 `__myl_CastMeanSubMulMeanAddSqrtDivMulMulAddDivErfAddMulMulCast_myl0_372`。此層的外部張量皆顯示 `Half`，原本要求保留 FP32 的 Pow 沒有可單獨查核的層。此處的 FP16 統計描述融合邊界，Pow 的實際算術精度未能判定。第一個 attention Softmax 也被拆入兩個具有混合格式邊界的融合 kernel。

ORT 1.31.1 TensorRT EP 的對照組使用預建 provider。即使開啟 `trt_detailed_build_log`，其序列化 engine 的 Inspector 詳細度仍為 `LAYER_NAMES_ONLY`。這些 engine 的原始 JSON 會列出層名，層精度標為未知。這份資料無法給出 ORT EP 對照組的 FP16／FP32 層數。

| 配置 | N | FP16 邊界層 | FP32 邊界層 | 混合邊界層 | 未知 | 有 FP16 邊界的指定算子 |
|---|---:|---:|---:|---:|---:|---:|
| tensorrt | 1 | — | — | — | 377 | — |
| tensorrt | 2 | — | — | — | 419 | — |
| tensorrt-fp16 | 1 | — | — | — | 350 | — |
| tensorrt-fp16 | 2 | — | — | — | 392 | — |
| tensorrt-fp16-layernorm | 1 | — | — | — | 350 | — |
| tensorrt-fp16-layernorm | 2 | — | — | — | 392 | — |
| strong-fp32 | 1 | 0 | 379 | 0 | 2 | — |
| strong-fp32 | 2 | 0 | 417 | 0 | 2 | — |
| autocast | 1 | 133 | 50 | 191 | 2 | 149/149 |
| autocast | 2 | 130 | 91 | 170 | 2 | 149/149 |
| attention-fp32 | 1 | 64 | 167 | 122 | 2 | 101/101 |
| attention-fp32 | 2 | 82 | 187 | 122 | 2 | 101/101 |
| decoder-fp32 | 1 | 59 | 177 | 120 | 2 | 98/98 |
| decoder-fp32 | 2 | 77 | 196 | 120 | 2 | 98/98 |
| last4-fp32 | 1 | 51 | 209 | 100 | 2 | 82/82 |
| last4-fp32 | 2 | 65 | 232 | 100 | 2 | 82/82 |
| early-mlp-fp16 | 1 | 27 | 319 | 24 | 2 | 24/24 |
| early-mlp-fp16 | 2 | 24 | 357 | 24 | 2 | 24/24 |

表格採用 audit 的可見張量邊界分類，包含融合層可見的格式。`layer-info` 也保留另外計數的融合類別。所有自建混合組指定的 MatMul／Conv 都在對應 metadata 中找到 FP16 邊界。這些證據覆蓋可見的執行格式，融合內部仍以上述限制為準。

## N=2 強型別建置修正

N=2 的原始 ONNX 在 ORT CPU 關閉最佳化執行時，六個案例遮罩皆與 PyTorch FP32 完全一致，表示匯出的 feature ensemble 計算正確。舊 engine 的靜態繫結為 `images`／`masks` 各 `[2, 3, 896, 448]`，`pred` 為 `[1, 3, 448, 448]`。用 TensorRT 的 `set_tensor_address` 按名稱繫結並直接執行時，六個案例的原始預測與同一 engine 經 EPContext 的結果逐值相同。降低 TensorRT 建置最佳化層級到 0 仍得到相同的六個未達標案例與一致率。

問題定位在 TensorRT 10.16.1.11 直接載入並建置原始 N=2 ONNX 時的數值轉譯。對同一 ONNX 先執行 ORT CPU 的 `ORT_ENABLE_BASIC`，保留原來的模型介面與 feature ensemble，再交付相同的強型別 builder 與 EPContext。標準 ONNX 圖由 4,613 節點縮為 1,184 節點，形狀與位置索引的常數表達式被摺疊，線性層也可折成 Gemm。原始 ONNX 留在既有路徑，N=1 仍使用原圖。建置器在基本最佳化後套用各組精度，再序列化 engine。

對舊 engine 最差的 `bike-packing-n2` 做消融，停用基本最佳化中的 `ConstantFolding` 仍是 0.842795。只保留常數摺疊及其必要處理、停用所測的其餘最佳化時，回到 1.0。後一份圖保留原有的 145 個 MatMul 且未產生 Gemm，`Shape`、`Gather`、`Range` 都已摺疊。這將問題縮小到 TensorRT 處理原始圖中未摺疊的常數子圖。具體觸發錯誤的單一節點尚未定位。消融紀錄在 `output/fp16-mixed/n2-diagnostic/ablation.log`。

N=2 硬體回歸測試逐案例要求遮罩一致率 ≥ 0.999。舊強型別 FP32 engine 在六個案例都觸發斷言，最低 0.842795。正式修正後六個案例皆得 1.0，整組 `strong-fp32` 達 36/36。測試入口為 `j strong-fp32-check`。

## 量測方法

- 測試集沿用 #36 的 36 個案例，包含 30 個 N=1 與 6 個 N=2。逐案例用 PyTorch 純 FP32 的輸出遮罩計算像素一致率。達標條件為每個案例皆 ≥ 0.999。
- 每個案例暖機 3 次並記錄 10 次。依 N 合併同組樣本，以線性插值回報中位數、p10 與 p90。各配置串行量測。端到端包含前處理、推論及後處理，排除影像讀取與寫檔。Rust session 計時範圍是 `session.run`，包含預設的 CPU／GPU 資料搬移。PyTorch 對應欄採用既有 API 的 `prompt()` 壁鐘時間，計時邊界與 Rust session 有差異。PyTorch 與 Rust 的端到端耗時也分別來自不同 API，表中的 PyTorch 延遲僅作該管線的基準。TensorRT 混合精度的速度差異以同為自建 engine／EPContext 的 `strong-fp32` 為對照。
- TensorRT 對照組使用 ORT TensorRT EP 的冷快取建置時間，取自 TensorRT EP 日誌。強型別組計時範圍為 TensorRT API 的 `build_serialized_network`，N=2 的 ORT CPU 圖準備與 ONNX parser 耗時在此計時範圍之外。正式延遲樣本使用已建妥的 engine。
- 環境為 WSL2、GeForce RTX 5070 Ti、PyTorch 2.7.1+cu128、ORT 1.31.1、TensorRT 10.16.1.11。每組啟動前以 `nvidia-smi` 確認 GPU 空閒，完整快照保存在各配置的 `nvidia-smi.log`。TensorRT 關閉 TF32，PyTorch 純 FP32 基準也關閉 TF32。

## 精度配置

| 配置 | FP16 範圍 |
|---|---|
| `torch-autocast` | PyTorch CUDA autocast，作用範圍為模型 forward，模型返回的預測轉為 FP32 後沿用既有後處理。 |
| `tensorrt` | FP32 對照，TensorRT EP 不啟用 FP16。 |
| `strong-fp32` | 使用與混合組相同的強型別 parser、builder 與 Rust EPContext，原圖的 FP32 浮點張量維持 FP32。 |
| `tensorrt-fp16` | 全圖開放 TensorRT 選用 FP16。 |
| `tensorrt-fp16-layernorm` | 同全圖 FP16，啟用 ORT 的 LayerNorm FP32 fallback。此選項保留 LayerNorm 分解中的 Pow／Reduce 為 FP32。 |
| `autocast` | 啟發自 PyTorch autocast。在 ONNX 為 MatMul、Gemm、Conv 指定 FP16 輸入與輸出型別，其餘運算以原值型別執行。 |
| `attention-fp32` | 在上組基礎上保留 QK 與 AV 的 MatMul 為 FP32。 |
| `decoder-fp32` | 再保留整個 decoder head 為 FP32。 |
| `last4-fp32` | 再保留 encoder 最後 4 個 block 為 FP32。 |
| `early-mlp-fp16` | 僅 encoder 前 12 個 block 的 MLP 線性層（MatMul／Gemm）使用 FP16。整個 attention、patch embedding 和 decoder 保留 FP32。 |

兩種 N 的 PyTorch forward dtype 追蹤都觀察到 52 次 `native_layer_norm` 為 FP32，24 次 Softmax 的輸出為 FP32。decoder LayerNorm 的通道平均仍是 FP16，平方與後續的變異數平均為 FP32。N=2 的 feature ensemble 另有 24 次 FP16 平均。線性層的 `addmm`、attention 的 `bmm` 與卷積使用 FP16 輸入及輸出。追蹤原始資料在 `autocast-ops.json`，計時執行不掛追蹤。

混合配置在 TensorRT 10 的 strongly typed network 使用顯式 Cast。N=2 的基本最佳化可先將線性層折成 Gemm，因此指定的 Gemm 的 bias 也是 Cast 轉換的輸入。FP16 運算的輸出以 Cast 恢復 FP32 後再接入後續節點，因此 Softmax、LayerNorm、reduction 與殘差加法保留原圖的 FP32 張量型別。這是從 PyTorch autocast 的運算分工推導的配置。PyTorch 與 TensorRT 各自決定 kernel、累加精度與融合方式。Rust 透過 TensorRT EP 的 EPContext 讀取序列化 engine，沿用既有前後處理及延遲迴圈。

## 重現

先備妥 #35 的 `data/testset`、`output/onnx/seggpt_n{1,2}.onnx`、`output/torch-fp32`、`seggpt-rust-spike:local` 及 TensorRT 10.16.1.11 動態函式庫。從 repo 根目錄執行以下命令。預設從 checkout 往上尋找測試集，也可設定 `SEGGPT_WORKSPACE`。若 TensorRT 函式庫目錄與 recipe 預設不同，設定 `SEGGPT_TRT10_LIB_DIR` 為容器內含 `libnvinfer.so.10` 的路徑。

```bash
j() { just --justfile tools/fp16_mixed/justfile "$@"; }
j test
j bindings
j build
j trt strong-fp32
j strong-fp32-check
j trt early-mlp-fp16
j trt tensorrt
j trt tensorrt-fp16
j trt tensorrt-fp16-layernorm
j trt autocast
j trt attention-fp32
j trt decoder-fp32
j trt last4-fp32
j summary torch-autocast tensorrt tensorrt-fp16 tensorrt-fp16-layernorm strong-fp32 autocast attention-fp32 decoder-fp32 last4-fp32 early-mlp-fp16
j diagnose
j audit tensorrt tensorrt-fp16 tensorrt-fp16-layernorm strong-fp32 autocast attention-fp32 decoder-fp32 last4-fp32 early-mlp-fp16
```

原始結果、逐案例一致率、建置紀錄、`layer-info-n{1,2}.json`、`layer-audit-n{1,2}.json`、精度清單及彙整表位於 `output/fp16-mixed/`。序列化 engine 保存在固定的 `.cache/fp16-mixed/engines/<config>/`。重跑同一組時，該配置的 engine 會冷建置。
