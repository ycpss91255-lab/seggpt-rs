# Jetson AGX Orin 的 Python＋ORT 與 Rust＋ORT 歸因

實驗以相同的 aarch64 Docker 執行環境、ORT GPU 1.24.0、CUDA、cuDNN、TensorRT、ONNX 和預建 engine 比較兩端。Rust 用 ORT C API 24，Python 用同一個 wheel 的 Python 綁定。兩端關閉 TF32 與 CPU EP fallback，依 N 配對 CUDA arena 設定，並在 session 建立後執行 glibc `malloc_trim(0)`。同一案例的第一組 prompt 重複 N 次。

暖機資料排除五次暖機與 PNG 讀寫。前處理涵蓋 resize、拼接與正規化，session 涵蓋同步 ORT 呼叫，後處理涵蓋輸出取值與遮罩轉換。逐筆加總後計算端到端 p50、p90、p99。信賴區間以配對程序各自的分位數差值計算，使用 Student t 區間。暖機三對程序及冷啟動五對程序各自保留執行順序與原始樣本。冷啟動就緒時間從啟動 worker 算到輸入解碼、session 建立與 trim 完成。另記錄首筆三段和及啟動到首筆回傳時間。冷啟動使用新程序，既有檔案快取可被重用。

量測以最高時脈鎖定執行，`ack-on.txt` 與 `ack-off.txt` 由受控主機程序回覆。GPU 負載期間由主機現有 tegrastats 唯讀取樣，每 500 ms 寫入原始行，容器每 500 ms 另記 MemAvailable 和可讀取的 thermal cooling state。時脈快照及 tegrastats 即時欄位覆蓋率分開呈現。訊號缺失記為未知。單軌能耗在量測窗內積分，另報告涵蓋率。模組估計採用 #11 同一組三軌，板上若有直接 VDD_IN 讀值則獨立列出。N=1 長測的首尾各 120 秒以推論完成時刻分組。

## 執行

工作區與程式碼、模型、輸出皆放在 Jetson 本機工作區。Jetson 暖機、冷啟動、長測需要獨占 GPU。

1. 使用本目錄的 Dockerfile 從既有 `seggpt-jetson:i11` 建立 `seggpt-jetson:i35-shared`。以 `cargo build --locked --release --no-default-features --features jetson --bin seggpt_rs` 在 Jetson 容器建置 worker。
2. 準備 `seggpt_n{1,2,4,8}.onnx` 與 `context_n{1,2,4,8}.onnx` 模型目錄。以 `python3 -m tools.attribution.jetson.context N ENGINE_DIRECTORY MODEL_DIRECTORY` 包裝完整 FP32 engine。可用 `--build ONNX` 先生成 engine。兩端使用同一份唯讀模型與 engine 檔案，先執行 `--smoke`，檢查 ORT profile 的 provider 與遮罩一致性。
3. 在主機等待獨占 GPU，確認時脈請求目錄由授權背景程式處理。把主機 `tegrastats --interval 500` 的輸出寫到 `OUTPUT/host-tegrastats.tsv`，每行加上 Unix epoch 秒數（含小數）及 tab。由主機啟動時脈握手時，先等 `ack-on` 更新、請求檔消失，並保存 `OUTPUT/ack-on.txt`，再啟動正式量測容器。結束後送出 `request-off` 並保存新回執。
4. 在 NVIDIA runtime 容器中設定 `SEGGPT_WORKSPACE`、`SEGGPT_TESTSET` 並掛載工作區。從 checkout 執行下列命令。若由容器發送時脈請求，可另傳 `--clocks CLOCK_REQUEST_DIRECTORY`。

```sh
python3 -m tools.attribution.jetson.runner OUTPUT MODELS RUST_BINARY
python3 -m tools.attribution.jetson.summary OUTPUT
```

`runner` 可用 `--n` 或 `--ep` 選擇矩陣子集。進行中的資料先留在 Jetson，公開前核對路徑、主機名、IP 和帳號。以 `python3 -m unittest discover -s tools/attribution/jetson/tests` 執行統計及工具測試。

`public_data` 只收集公開所需的原始結果、遙測、記憶體、建置錯誤及經篩選的主機快照。可在私人環境透過 `--omit` 額外指定已知的主機或帳號識別字，發布前仍須檢查封存檔內容。

```sh
python3 -m tools.attribution.jetson.public_data OUTPUT i35-jetson-attribution.tar.gz
```
