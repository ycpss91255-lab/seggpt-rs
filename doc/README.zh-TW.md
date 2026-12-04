# seggpt

**[English](../README.md)** | **[繁體中文](README.zh-TW.md)** | **[简体中文](README.zh-CN.md)** | **[日本語](README.ja.md)**

SegGPT visual prompt 分割 backend。給定一張 target image 與一組以上的 `(reference_image, reference_mask)` 對，透過穩定的 Python API 或 HTTP wrapper 回傳 raw mask。模型權重採用 BAAI SegGPT ViT-Large。

本 repo 只負責純推論。Mask 完整性判斷、bbox 計算、RLE 編碼、status code 都是下游 consumer 的責任。

## 架構

三層分層，由下往上包：

| Layer | 路徑 | 職責 |
|---|---|---|
| Layer 1 | `src/seggpt/runtime/` | Kernel — SegGPT model + service code（stateful `target` / `prompt` / `reset`）。內部用，不對外暴露。 |
| Layer 2 | `src/seggpt/api/` | 穩定 Python API：`SegGPTBackend.infer(target, refs, masks)` -> raw `{mask, class_id, inference_latency_ms, gpu_mem_mb}`。Stateless one-shot。下游 consumer 應該 import 的入口。 |
| Layer 3 | `rust/seggpt_rs/src/bin/seggpt-http.rs` | 供外部用戶端呼叫的 Rust HTTP 服務。 |

## Quick Start

```bash
cd docker
just docker build        # 建 devel image
just docker build test   # lint + smoke test
just docker run          # 啟動容器（掛載 model + prompts）
```

容器內走 Python API：

```python
from seggpt.api import SegGPTBackend

backend = SegGPTBackend(
    model_path="/workspace/model/seggpt_vit_large.pth",
    config_path="/workspace/config/seggpt_vit_large.yaml",
)
result = backend.infer(target_image, reference_images, reference_masks)
# {'mask': ndarray (C,H,W), 'class_id': ndarray, 'inference_latency_ms': float, 'gpu_mem_mb': float}
```

走 HTTP（Layer 3），啟動方式見 [HTTP API](rust-http.md)：

將 `TESTSET` 設為含 hmbb PNG 的測試集目錄，並以 `instance 2` 啟動服務。

```bash
curl --fail-with-body --silent --show-error http://localhost:8888/healthz
curl --fail-with-body --silent --show-error http://localhost:8888/infer \
    -F "target=@$TESTSET/hmbb_3.png" \
    -F "refs=@$TESTSET/hmbb_1.png" -F "refs=@$TESTSET/hmbb_2.png" \
    -F "masks=@$TESTSET/hmbb_1_mask.png" -F "masks=@$TESTSET/hmbb_2_mask.png" \
    -o http-mask.json
```

## 目錄結構

```
seggpt/
├── docker/                      Docker 環境（base subtree）
│   ├── .base/                   來自 ycpss91255-lab/base 的 git subtree
│   ├── Dockerfile               per-repo Dockerfile
│   ├── compose.yaml             setup.sh 自動產生（請勿手動編輯）
│   ├── setup.toml               per-repo runtime 設定（疊在 .base/dist/setup.toml 上）
│   └── test/bats/smoke/         docker image smoke tests（bats）
├── src/
│   └── seggpt/                  Python package（安裝為 `seggpt`）
│       ├── runtime/             Layer 1 kernel（移植自舊 SegGPT model + service）
│       ├── api/                 Layer 2 Python API（穩定契約）
│       └── server/              Python server 預留目錄
├── third_party/
│   └── detectron2/              detectron2 v0.6（git subtree）
├── test/
│   ├── unit/                    pytest unit tests
│   ├── integration/             pytest integration tests
│   └── smoke/                   pytest smoke tests
└── doc/
    ├── changelog/CHANGELOG.md
    ├── test/TEST.md
    └── README.{zh-TW,zh-CN,ja}.md
```

## Linux x86-64 Rust 執行映像

Rust aarch64／Jetson 執行映像需實機驗證。見 [#41](https://github.com/ycpss91255-lab/seggpt/issues/41)。

用 Docker 建置執行映像，並在獨立的容器內跑 CPU 測試。測試使用 repo 內的 golden fixture，執行時停用網路。建置映像需要網路。

```bash
just rust-runtime-image --no-cache
just rust-runtime-test --no-cache
```

在 WSL2 執行 GPU 冒煙測試前，將 `instance_n2.onnx` 放在 `SEGGPT_WORKSPACE` 內的模型目錄。可使用既有產物，或將權重放到工作區的 `model/seggpt_vit_large.pth`，再用以下指令匯出。

```bash
# SEGGPT_WORKSPACE must contain this checkout.
export SEGGPT_WORKSPACE=/path/to/workspace
just --justfile tools/spike/justfile onnx-build-image
just --justfile rust/justfile api-model instance 2
```

將模型目錄傳給冒煙測試。測試會在執行期掛載 ONNX、確認 GPU 空閒，並比對 hmbb 預期遮罩。通過門檻為 mIoU > 0.9。

```bash
just rust-runtime-smoke "$SEGGPT_WORKSPACE/output/i39/models"
```

結果見 [Rust 執行映像量測](rust-runtime.md)。

## 測試

詳細測試清單見 [TEST.md](test/TEST.md)。

## 授權

Apache-2.0。見 [LICENSE](../LICENSE)。
