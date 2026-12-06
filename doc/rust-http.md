# Rust HTTP API

Rust HTTP 服務預設監聽 `0.0.0.0:8888`。可透過 `SEGGPT_HTTP_BIND` 設定監聽位址與埠。

```text
seggpt-http [--ep cpu|cuda | --tensorrt-context] MODEL_DIR [MODE N ...]
```

每組 `MODE N` 指定一個執行模式與參考組數。預設載入 `instance 1`。例如 `/models instance 1 instance 2 semantic 4` 會在監聽前建立三個 session，使用同一程序中對應的 session 回應後續請求。CUDA FP32 使用 `instance_nN.onnx` 或 `semantic_nN.onnx`。加上 `--tensorrt-context` 會使用帶有 `_ctx` 後綴的模型及其相對路徑的預建引擎。每個已載入的模型都會占用記憶體，部署時請依 GPU 容量選擇組合。任何模型或 EP 載入失敗時程序會退出。

從 repo 根目錄執行 `just build` 建置 `seggpt-http:local`，再以 `MODEL_DIR=/path/to/models just run instance 2` 啟動。recipe 預設傳入 `--ep cpu`，回應的 `gpu_mem_mb` 為 0。設定 `SEGGPT_HTTP_EP=cuda` 可改用 CUDA FP32。直接執行映像時，base entrypoint 接受完整命令，未覆寫時執行 `seggpt-http /models`，由程式預設選擇 CUDA FP32。TensorRT context 的啟動方式如下。

```bash
docker run --rm --gpus all -p 127.0.0.1:8888:8888 \
    -v "$MODEL_DIR:/models:ro" seggpt-http:local \
    seggpt-http --tensorrt-context /models instance 2
```

容器以非 root 使用者執行，掛載的模型和相對路徑引用的外部資料須可讀。 [Docker 映像指南](../docker/README.md) · [Rust CPU 推論](rust-cpu.md)

可設定 `SEGGPT_HTTP_IMAGE` 覆寫 `just build` 和 `just run` 使用的映像標籤。`just run` 接受模型的 `MODE N` 組合，只能透過 `SEGGPT_HTTP_EP` 選擇 `--ep`。需使用其他 HTTP 選項時，請用上方的 `docker run` 方式傳入完整命令。

## GET /healthz

程序完成所有模型與 EP 初始化並開始監聽後，回應 HTTP 200 與 `{"status":"ok"}`。推論期間仍可查詢健康狀態。

## POST /infer

使用 `multipart/form-data`。

| 欄位 | 格式 |
| --- | --- |
| `target` | 一張 PNG 目標影像，解碼為 RGB8。 |
| `refs` | 重複欄位，每個欄位放一張 PNG 參考影像，依送出順序排列。 |
| `masks` | 重複欄位，每個欄位放一張 PNG 遮罩，解碼為灰階 8 位元，正值表示前景。第 i 張遮罩對應第 i 張參考影像，兩者解析度須一致。 |
| `mode` | 選填，`instance`（預設）或 `semantic`。模式及參考組數須對應啟動時已載入的模型。 |
| `class_id` | 選填，JSON 巢狀整數陣列，每張遮罩一列、每列一個整數，例如 `[[0],[1]]`。省略時每張遮罩使用類別 0。負值表示忽略，最大值為 31。 |

成功時回應 HTTP 200 與 JSON。以下是單像素結果的範例。

```json
{"mask":[true],"shape":[1,1,1],"class_id":[0],"inference_latency_ms":7.2,"gpu_mem_mb":128.0}
```

`mask` 是連續一維布林陣列，按照 `shape=[C,H,W]` 的 CHW 順序排列，索引為 `(c * H + y) * W + x`。`class_id[c]` 是第 c 個平面的類別 ID。`inference_latency_ms` 與 `gpu_mem_mb` 沿用 Rust API 的推論計時與 CUDA arena 峰值語意。

錯誤使用 `{"error":"錯誤訊息"}`。無效 multipart、解碼失敗、尺寸不符、未載入的模式與參考組數回 400。未知路由回 404，方法不符回 405。讀取 multipart 超過 15 秒回 408，請求超過 32 MiB 回 413。每張 PNG 的寬高各以 4096 為上限，每張 PNG 的像素數和總輸出布林值各以 4,194,304 為上限。推論執行失敗回 500。

每個程序一次只處理一個 `POST /infer`，從讀取 multipart 開始占用名額，到推論與 JSON 編碼完成後釋放。上傳逾時會釋放名額，其他並發推論立即回 429。解碼、推論與 JSON 編碼在 Tokio 的阻塞執行緒上執行。若客戶端在推論開始後斷線，已開始的推論會執行完畢並釋放名額。如果推論發生 Rust panic，該請求回 500，受影響的 session 會釋放，同一組合的下一筆請求會重新載入 session。

## 與 CLI 逐像素比對

使用 [README 的 hmbb 請求](../README.md) 產出 `http-mask.json`。停止 HTTP 容器後，以同一 EP、模型與 PNG 輸入執行 CLI。以下使用 README 的 CPU 範例。令 `OUTPUT` 指向包含 `http-mask.json` 的目錄。

```bash
just rust-runtime-image
docker run --rm --network none -v "$MODEL_DIR:/models:ro" -v "$TESTSET:/case:ro" \
    -v "$OUTPUT:/output" seggpt-i40-runtime:local --ep cpu /models /case/hmbb_3.png /output/cli-mask.png \
    /case/hmbb_1.png /case/hmbb_1_mask.png /case/hmbb_2.png /case/hmbb_2_mask.png

docker build --target smoke-tools -t seggpt-smoke:local rust
docker run --rm -i -v "$OUTPUT:/output:ro" --entrypoint python seggpt-smoke:local - <<'PY'
import json
from PIL import Image

with open("/output/http-mask.json") as file:
    response = json.load(file)
with Image.open("/output/cli-mask.png") as image:
    assert response["shape"] == [1, image.height, image.width]
    assert response["class_id"] == [0]
    http_mask = response["mask"]
    assert all(type(pixel) is bool for pixel in http_mask)
    cli_mask = list(image.convert("L").get_flattened_data())
    different = sum(http != (cli > 0) for http, cli in zip(http_mask, cli_mask, strict=True))
    print(f"差異像素 {different} / {len(cli_mask)}")
    assert different == 0
PY
```
