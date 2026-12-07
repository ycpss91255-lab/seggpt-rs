# Rust HTTP API

Rust HTTP 服務預設監聽 `0.0.0.0:8888`。可透過 `SEGGPT_HTTP_BIND` 設定監聽位址與埠。

```text
seggpt-http [--ep cpu|cuda | --tensorrt-context] MODEL_DIR [MODE N ...]
```

每組 `MODE N` 指定一個執行模式與參考組數。預設載入 `instance 1`。例如 `/models instance 1 instance 2 semantic 4` 會在監聽前建立三個 session，使用同一程序中對應的 session 回應後續請求。一般 Instance ONNX 優先使用 `instance_nN.onnx`，缺檔時使用匯出器命名的 `seggpt_nN.onnx`。Semantic 使用 `semantic_nN.onnx`。任何模型或 EP 載入失敗時程序會退出。

從 repo 根目錄執行 `just build` 建置 `seggpt-http:local`，再以 `MODEL_DIR=/path/to/models just run instance 2` 啟動。recipe 預設傳入 `--ep cpu`，設定 `SEGGPT_HTTP_EP=cuda` 可改用 CUDA FP32。偵測到 `/dev/dxg` 時，recipe 使用 `--device /dev/dxg -v /usr/lib/wsl:/usr/lib/wsl:ro`，其他主機使用 `--gpus all`。映像的 `LD_LIBRARY_PATH` 已包含 `/usr/lib/wsl/lib`。可設定 `SEGGPT_HTTP_GPU_FLAGS`，以空白分隔 Docker GPU 引數來覆寫自動選擇。明確給空值會省略 GPU 引數。

可設定 `SEGGPT_HTTP_IMAGE` 覆寫 `just build` 和 `just run` 的映像標籤。直接 `docker run` 可傳入完整命令，映像的預設命令為 `seggpt-http /models`，由程式選擇 CUDA FP32。

## TensorRT EPContext

在有 GPU 的建置環境，令 `MODEL_DIR` 指向含有 N=1、N=2 Instance ONNX 的目錄，`CONTEXT_DIR` 指向另一個可寫目錄。以下指令用 `docker/Dockerfile` 的 `native` 階段建置工具映像，再產生 `instance_n1_ctx.onnx`、`instance_n2_ctx.onnx` 與 `engines/`。預建指令採用與 `just run` 相同的 GPU 掛載與覆寫。可用 `SEGGPT_TRT_CONTEXT_IMAGE` 選擇工具映像標籤。

```bash
just trt-context-image
just trt-context "$MODEL_DIR" "$CONTEXT_DIR"

# WSL2 rootless Docker
docker run --rm --device /dev/dxg -v /usr/lib/wsl:/usr/lib/wsl:ro \
    -p 127.0.0.1:8888:8888 -v "$CONTEXT_DIR:/models:ro" seggpt-http:local \
    seggpt-http --tensorrt-context /models instance 2
```

使用 NVIDIA Container Toolkit 的 Linux 主機可將上例的 GPU 掛載換成 `--gpus all`。保留 `_ctx.onnx` 與 `engines/` 的相對路徑，並讓容器內的非 root 使用者可以讀取。預建與 `seggpt-http`、`seggpt-infer` 的 EPContext 啟動皆設定 `NVIDIA_TF32_OVERRIDE=0`；直接使用 Rust library 時，請在啟動程序前自行設定此環境變數。

## 執行緒與記憶體

`SEGGPT_ORT_INTRA_OP_THREADS` 設定每個 session 在算子內的執行緒數。`SEGGPT_ORT_INTER_OP_THREADS` 設定算子之間的執行緒數，並啟用平行圖執行。兩者接受正整數，省略時沿用 ORT 預設。`just run` 會轉傳這兩個變數。若直接使用 `docker run`，分別加上相應的 `-e`。rootless Docker 顯示 `Cgroup Driver: none` 時，`--cpus` 無效。

CUDA FP32 的每個 Instance session 有自己的 arena。桌機實測 N1 約 2,753 MiB，N2 約 4,080 MiB，同時載入的參考合計為 6,833 MiB。權重、引擎及其他配置也可能額外使用 VRAM。GPU 模式啟動前會限時透過 `nvidia-smi` 查詢 GPU 0 的可用 VRAM。可用量低於估計、缺少配置估計或查詢失敗時會寫出警告，服務仍會嘗試載入模型。 [Docker 映像指南](../docker/README.md) · [Rust CPU 推論](rust-cpu.md)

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

`mask` 是連續一維布林陣列，按照 `shape=[C,H,W]` 的 CHW 順序排列，索引為 `(c * H + y) * W + x`。`class_id[c]` 是第 c 個平面的類別 ID。`inference_latency_ms` 沿用 Rust API 的推論計時。`gpu_mem_mb` 在 CUDA EP 回傳 ORT CUDA allocator 的峰值（MiB），CPU 與 TensorRT EPContext 固定回傳 0。TensorRT 的實際用量需由外部 GPU 工具觀察。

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
