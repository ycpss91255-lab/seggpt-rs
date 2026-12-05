# SegGPT Rust 推論 API

`SegGpt::infer(target, refs, masks, mode, class_id)` 接收 HWC RGB 影像與 CHW 或 HW 遮罩。影像可用 `u8` 或 [0, 1] 的 `f32`，遮罩另支援 `bool`。Rust 型別限制可傳入的 dtype，執行時檢查陣列長度、解析度、非空維度、浮點值域與 prompt 配對。

```rust
use seggpt_rs::{Input, Mode, Pixels, SegGpt};

fn example() -> Result<(), Box<dyn std::error::Error + Send + Sync>> {
    let mut model = SegGpt::new("output/i39/models");
    let target = Input { shape: &[1, 2, 3], data: Pixels::U8(&[0; 6]) };
    let refs = [target];
    let masks = [Input { shape: &[1, 2], data: Pixels::Bool(&[true, false]) }];
    let result = model.infer(target, &refs, &masks, Mode::Instance, None)?;
    assert_eq!(result.shape, [1, 1, 2]);
    assert_eq!(result.class_id, [0]);
    Ok(())
}
```

`mask` 是按 `shape = [C, H, W]` 展平的布林陣列，類別軸依 `class_id` 排列。省略 ID 時，各 ref 的通道數必須一致。指定 ID 時，每張 ref 都要提供與遮罩通道數相同的 ID 陣列。負 ID 的通道會忽略，輸出類別為 0 到最大非負 ID，全部忽略時回傳零個通道。每次呼叫都從傳入的 prompt 建構輸入。

Instance 對每個輸出類別執行一次 forward。Semantic 依面積及輸入順序為 prompt 著色，再執行一次 forward，使用顏色表前 C 項作 argmin。同距離取最先出現的類別。Python 在 `np.abs` 之前以 `uint8` 相減，Rust 保留相同的 8 位元溢位語意。

## 與 Python 的邊界差異

| 情況 | Rust | Python |
| --- | --- | --- |
| 輸入 dtype 與浮點值域 | `Pixels` 限制 dtype，影像與遮罩的 F32 值域都須為 [0, 1]，NaN 亦拒絕。 | 影像的浮點值由前處理乘 255 後轉成 `uint8`，遮罩才檢查浮點值域。 |
| 輸入錯誤訊息 | 以 Rust 錯誤回報形狀、解析度或值域，例如「F32 像素須在 [0, 1]」。 | 對應的 `ValueError` 可列出 ref 索引、shape、dtype 或遮罩的 min/max。 |
| `class_id` 長度不符 | 檢查 ref 數與各 ref 的通道數，在任何 forward 前回報錯誤。 | 顯式 ID 由 `_check_class_id` 推得最大類別，短陣列在遮罩轉換時可能觸發 `IndexError`。 |
| 全部 ID 為負 | 兩種模式均回傳 `[0, H, W]` 與空的 `class_id`。 | Instance 回傳 shape `(0,)`，semantic 建立顏色表時出錯。 |

## 依 N 選擇固定模型

模型檔名為 `instance_n{N}.onnx` 或 `semantic_n{N}.onnx`。任一正整數 N 皆可傳入，需先匯出對應的模型並受匯出環境與 GPU 容量限制。N=1 用單 prompt 圖，N>1 保留 feature ensemble。固定圖沿用 [spike 的逐案例與 N sweep 驗證](rust-spike-report.md)，每個 N 都能以完整的 prompt 組合直接量測。此作法每種模式、每個 N 都會各存一份約 1.4 GB 的模型。每個 `SegGpt` 保留最近使用的 session，切換模式或 N 時重新載入。推論 API 與 spike CLI 共用 CUDA provider 設定。N ≥ 4 使用 `SameAsRequested` 與 cuDNN `Heuristic`，N=8 額外停用最大卷積 workspace 並將 CUDA arena 上限設為 15 GiB。

`inference_latency_ms` 的計時涵蓋 prompt 前處理、forward、後處理及 allocator 統計查詢。切換模型時包含 session 冷載入。下表的 sweep 採每組 3 次暖機及 5 次記錄，記載中位數，排除圖片解碼、target resize 與 session 冷載入。Instance sweep 採單一類別，兩種模式均執行一次 forward。

`gpu_mem_mb` 以 MiB 表示同一固定模型 session 的 ORT CUDA arena `MaxInUse`。它涵蓋該 allocator 的峰值，同模式與 N 的後續請求共用該峰值。Python 每次請求重置 PyTorch CUDA allocator 的峰值計數器。全部類別忽略時無需載入模型，兩項計量均為 0。

## 重現

在 repo 根目錄執行。沿用 spike 的 workspace、資料集、權重、Rust 1.92 cache 和 `seggpt-rust-spike:local` 映像。可用 `SEGGPT_WORKSPACE` 指定工作區。CUDA FP32 關閉 TF32。

```sh
just onnx-export-image
just -f rust/justfile test-api
for mode in instance semantic; do
  for n in 1 2 3 4 8; do
    just -f rust/justfile api-model "$mode" "$n"
  done
done
just -f rust/justfile test-api-gpu
```

CPU 測試使用 repo 內的固定 fixture。GPU 測試先執行 `nvidia-smi`，請確認 GPU 閒置。PyTorch 參考遮罩與 ONNX 存於工作區 `output/i39/`，逐案例驗收表也寫到同一目錄的 `summary.md`。

## RTX 5070 Ti／WSL2 驗收

DAVIS 使用 spike 的 35 個案例。Semantic 明確提供前景與背景兩個類別，instance 用單一前景類別。額外的 N=3、4、8 案例交替使用同一個 DAVIS 序列的兩個不同參考幀。N=3 每張 ref 明確指定 ID `[0, 2, -7]`，驗證稀疏類別與負 ID 忽略。N=4、8 使用前景與背景。GPU 驗收讀取既有的 FP32 案例清單與遮罩。像素一致率按案例在全 CHW 遮罩取平均。hmbb 使用 repo 整合測試的期望遮罩和 > 0.9 門檻。

| 模式 | DAVIS 達標案例 | DAVIS 最低一致率 | N=3 明確 ID | N=4 雙類別 | N=8 雙類別 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Instance | 35/35 | 0.999997560 | 1.000000000 | 1.000000000 | 1.000000000 |
| Semantic | 35/35 | 0.999975605 | 1.000000000 | 1.000000000 | 0.999995421 |

hmbb 的 instance mIoU 為 **0.938383046**。hmbb 對 PyTorch FP32 的 instance 一致率為 1.000000000，semantic 為 1.000000000。

N=1、2、3、4、8 已在這台 GPU 驗證。Instance N=1、2 以本 PR 的 `api-model` recipe 重新匯出，再與其他 N 一起執行驗收。延遲 sweep 使用同一張參考圖重複 N 次以控制輸入，逐案例一致率使用上文列出的不同參考幀。

### 逐案例結果


| 案例 | 模式 | N | C | 像素一致率 | hmbb mIoU | 延遲 ms | GPU MiB |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| bike-packing-n1 | instance | 1 | 1 | 1.000000000 | — | 116.040 | 2748.48 |
| blackswan-n1 | instance | 1 | 1 | 1.000000000 | — | 115.176 | 2748.48 |
| bmx-trees-n1 | instance | 1 | 1 | 1.000000000 | — | 116.088 | 2748.48 |
| breakdance-n1 | instance | 1 | 1 | 1.000000000 | — | 115.233 | 2748.48 |
| camel-n1 | instance | 1 | 1 | 1.000000000 | — | 115.192 | 2748.48 |
| car-roundabout-n1 | instance | 1 | 1 | 1.000000000 | — | 116.165 | 2748.48 |
| car-shadow-n1 | instance | 1 | 1 | 1.000000000 | — | 115.312 | 2748.48 |
| cows-n1 | instance | 1 | 1 | 1.000000000 | — | 115.430 | 2748.48 |
| dance-twirl-n1 | instance | 1 | 1 | 1.000000000 | — | 117.159 | 2748.48 |
| dog-n1 | instance | 1 | 1 | 1.000000000 | — | 115.699 | 2748.48 |
| dogs-jump-n1 | instance | 1 | 1 | 1.000000000 | — | 115.555 | 2748.48 |
| drift-chicane-n1 | instance | 1 | 1 | 1.000000000 | — | 115.042 | 2748.48 |
| drift-straight-n1 | instance | 1 | 1 | 1.000000000 | — | 115.491 | 2748.48 |
| goat-n1 | instance | 1 | 1 | 1.000000000 | — | 115.657 | 2748.48 |
| gold-fish-n1 | instance | 1 | 1 | 1.000000000 | — | 116.034 | 2748.48 |
| horsejump-high-n1 | instance | 1 | 1 | 1.000000000 | — | 115.032 | 2748.48 |
| india-n1 | instance | 1 | 1 | 0.999997560 | — | 114.995 | 2748.48 |
| judo-n1 | instance | 1 | 1 | 1.000000000 | — | 115.018 | 2748.48 |
| kite-surf-n1 | instance | 1 | 1 | 1.000000000 | — | 114.855 | 2748.48 |
| lab-coat-n1 | instance | 1 | 1 | 1.000000000 | — | 115.017 | 2748.48 |
| libby-n1 | instance | 1 | 1 | 1.000000000 | — | 115.041 | 2748.48 |
| loading-n1 | instance | 1 | 1 | 1.000000000 | — | 115.550 | 2748.48 |
| mbike-trick-n1 | instance | 1 | 1 | 1.000000000 | — | 115.205 | 2748.48 |
| motocross-jump-n1 | instance | 1 | 1 | 1.000000000 | — | 115.150 | 2748.48 |
| paragliding-launch-n1 | instance | 1 | 1 | 1.000000000 | — | 114.922 | 2748.48 |
| parkour-n1 | instance | 1 | 1 | 1.000000000 | — | 115.066 | 2748.48 |
| pigs-n1 | instance | 1 | 1 | 1.000000000 | — | 120.404 | 2748.48 |
| scooter-black-n1 | instance | 1 | 1 | 1.000000000 | — | 115.447 | 2748.48 |
| shooting-n1 | instance | 1 | 1 | 1.000000000 | — | 115.918 | 2748.48 |
| soapbox-n1 | instance | 1 | 1 | 1.000000000 | — | 115.393 | 2748.48 |
| bike-packing-n2 | instance | 2 | 1 | 1.000000000 | — | 228.881 | 4101.21 |
| blackswan-n2 | instance | 2 | 1 | 1.000000000 | — | 228.646 | 4101.21 |
| bmx-trees-n2 | instance | 2 | 1 | 1.000000000 | — | 228.662 | 4101.21 |
| breakdance-n2 | instance | 2 | 1 | 1.000000000 | — | 229.734 | 4101.21 |
| camel-n2 | instance | 2 | 1 | 1.000000000 | — | 228.043 | 4101.21 |
| hmbb | instance | 2 | 1 | 1.000000000 | 0.938383046 | 229.245 | 4101.21 |
| sweep-n3 | instance | 3 | 3 | 1.000000000 | — | 1029.656 | 5506.45 |
| sweep-n4 | instance | 4 | 2 | 1.000000000 | — | 904.504 | 6644.75 |
| sweep-n8 | instance | 8 | 2 | 1.000000000 | — | 1939.010 | 11402.36 |
| bike-packing-n1 | semantic | 1 | 2 | 0.999986264 | — | 118.816 | 2752.48 |
| blackswan-n1 | semantic | 1 | 2 | 1.000000000 | — | 118.396 | 2752.48 |
| bmx-trees-n1 | semantic | 1 | 2 | 0.999980484 | — | 118.322 | 2752.48 |
| breakdance-n1 | semantic | 1 | 2 | 1.000000000 | — | 118.451 | 2752.48 |
| camel-n1 | semantic | 1 | 2 | 0.999997560 | — | 118.229 | 2752.48 |
| car-roundabout-n1 | semantic | 1 | 2 | 0.999995121 | — | 118.957 | 2752.48 |
| car-shadow-n1 | semantic | 1 | 2 | 0.999995121 | — | 118.384 | 2752.48 |
| cows-n1 | semantic | 1 | 2 | 0.999985363 | — | 119.220 | 2752.48 |
| dance-twirl-n1 | semantic | 1 | 2 | 0.999995121 | — | 119.518 | 2752.48 |
| dog-n1 | semantic | 1 | 2 | 1.000000000 | — | 119.265 | 2752.48 |
| dogs-jump-n1 | semantic | 1 | 2 | 0.999975605 | — | 118.546 | 2752.48 |
| drift-chicane-n1 | semantic | 1 | 2 | 1.000000000 | — | 118.294 | 2752.48 |
| drift-straight-n1 | semantic | 1 | 2 | 1.000000000 | — | 118.372 | 2752.48 |
| goat-n1 | semantic | 1 | 2 | 0.999995121 | — | 118.625 | 2752.48 |
| gold-fish-n1 | semantic | 1 | 2 | 1.000000000 | — | 119.048 | 2752.48 |
| horsejump-high-n1 | semantic | 1 | 2 | 1.000000000 | — | 118.986 | 2752.48 |
| india-n1 | semantic | 1 | 2 | 0.999997560 | — | 118.413 | 2752.48 |
| judo-n1 | semantic | 1 | 2 | 1.000000000 | — | 119.672 | 2752.48 |
| kite-surf-n1 | semantic | 1 | 2 | 1.000000000 | — | 119.086 | 2752.48 |
| lab-coat-n1 | semantic | 1 | 2 | 1.000000000 | — | 119.735 | 2752.48 |
| libby-n1 | semantic | 1 | 2 | 0.999995121 | — | 120.188 | 2752.48 |
| loading-n1 | semantic | 1 | 2 | 1.000000000 | — | 119.343 | 2752.48 |
| mbike-trick-n1 | semantic | 1 | 2 | 0.999995121 | — | 118.352 | 2752.48 |
| motocross-jump-n1 | semantic | 1 | 2 | 1.000000000 | — | 121.198 | 2752.48 |
| paragliding-launch-n1 | semantic | 1 | 2 | 0.999978044 | — | 118.834 | 2752.48 |
| parkour-n1 | semantic | 1 | 2 | 0.999995121 | — | 120.291 | 2752.48 |
| pigs-n1 | semantic | 1 | 2 | 0.999990242 | — | 124.082 | 2752.48 |
| scooter-black-n1 | semantic | 1 | 2 | 0.999990242 | — | 118.694 | 2752.48 |
| shooting-n1 | semantic | 1 | 2 | 0.999994575 | — | 119.689 | 2752.48 |
| soapbox-n1 | semantic | 1 | 2 | 0.999990242 | — | 119.235 | 2752.48 |
| bike-packing-n2 | semantic | 2 | 2 | 1.000000000 | — | 234.161 | 4078.93 |
| blackswan-n2 | semantic | 2 | 2 | 1.000000000 | — | 231.509 | 4078.93 |
| bmx-trees-n2 | semantic | 2 | 2 | 0.999995121 | — | 232.473 | 4078.93 |
| breakdance-n2 | semantic | 2 | 2 | 1.000000000 | — | 232.328 | 4078.93 |
| camel-n2 | semantic | 2 | 2 | 0.999995121 | — | 231.871 | 4078.93 |
| hmbb | semantic | 2 | 2 | 1.000000000 | — | 235.641 | 4078.93 |
| sweep-n3 | semantic | 3 | 3 | 1.000000000 | — | 349.752 | 5569.34 |
| sweep-n4 | semantic | 4 | 2 | 1.000000000 | — | 458.117 | 6644.75 |
| sweep-n8 | semantic | 8 | 2 | 0.999995421 | — | 984.150 | 11402.36 |

### 同一案例的 N sweep

| 模式 | N | forward 次數 | 延遲中位數 ms | GPU MiB |
| --- | ---: | ---: | ---: | ---: |
| instance | 1 | 1 | 115.825 | 2748.48 |
| instance | 2 | 1 | 228.872 | 4101.21 |
| instance | 3 | 1 | 345.459 | 5506.45 |
| instance | 4 | 1 | 453.914 | 6644.75 |
| instance | 8 | 1 | 973.989 | 11402.36 |
| semantic | 1 | 1 | 119.159 | 2752.48 |
| semantic | 2 | 1 | 233.643 | 4078.93 |
| semantic | 3 | 1 | 346.742 | 5569.34 |
| semantic | 4 | 1 | 460.379 | 6644.75 |
| semantic | 8 | 1 | 986.793 | 11402.36 |
