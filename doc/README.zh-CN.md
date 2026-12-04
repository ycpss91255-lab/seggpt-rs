# seggpt

**[English](../README.md)** | **[繁體中文](README.zh-TW.md)** | **[简体中文](README.zh-CN.md)** | **[日本語](README.ja.md)**

SegGPT visual prompt 分割 backend。给定一张 target image 与一组以上的 `(reference_image, reference_mask)` 对，通过稳定的 Python API 或 HTTP wrapper 返回 raw mask。模型权重采用 BAAI SegGPT ViT-Large。

本 repo 只负责纯推理。Mask 完整性判断、bbox 计算、RLE 编码、status code 都是下游 consumer 的责任。

## 架构

三层分层，由下往上包：

| Layer | 路径 | 职责 |
|---|---|---|
| Layer 1 | `src/seggpt/runtime/` | Kernel — SegGPT model + service code（stateful `target` / `prompt` / `reset`）。内部使用，不对外暴露。 |
| Layer 2 | `src/seggpt/api/` | 稳定 Python API：`SegGPTBackend.infer(target, refs, masks)` -> raw `{mask, class_id, inference_latency_ms, gpu_mem_mb}`。Stateless one-shot。下游 consumer 应该 import 的入口。 |
| Layer 3 | `rust/seggpt_rs/src/bin/seggpt-http.rs` | 供外部客户端调用的 Rust HTTP 服务。 |

## Quick Start

```bash
cd docker
just docker build        # 构建 devel image
just docker build test   # lint + smoke test
just docker run          # 启动容器（挂载 model + prompts）
```

容器内走 Python API：

```python
from seggpt.api import SegGPTBackend

backend = SegGPTBackend(
    model_path="/workspace/model/seggpt_vit_large.pth",
    config_path="/workspace/config/seggpt_vit_large.yaml",
)
result = backend.infer(target_image, reference_images, reference_masks)
# {'mask': ndarray (C,H,W), 'class_id': ndarray, 'inference_latency_ms': float, 'gpu_mem_mb': float}
```

走 HTTP（Layer 3），启动方式见 [HTTP API](rust-http.md)：

将 `TESTSET` 设为包含 hmbb PNG 的测试集目录，并以 `instance 2` 启动服务。

```bash
curl --fail-with-body --silent --show-error http://localhost:8888/healthz
curl --fail-with-body --silent --show-error http://localhost:8888/infer \
    -F "target=@$TESTSET/hmbb_3.png" \
    -F "refs=@$TESTSET/hmbb_1.png" -F "refs=@$TESTSET/hmbb_2.png" \
    -F "masks=@$TESTSET/hmbb_1_mask.png" -F "masks=@$TESTSET/hmbb_2_mask.png" \
    -o http-mask.json
```

## 目录结构

```
seggpt/
├── docker/                      Docker 环境（base subtree）
│   ├── .base/                   来自 ycpss91255-lab/base 的 git subtree
│   ├── Dockerfile               per-repo Dockerfile
│   ├── compose.yaml             setup.sh 自动生成（请勿手动编辑）
│   ├── setup.toml               per-repo runtime 配置（叠在 .base/dist/setup.toml 上）
│   └── test/bats/smoke/         docker image smoke tests（bats）
├── src/
│   └── seggpt/                  Python package（安装为 `seggpt`）
│       ├── runtime/             Layer 1 kernel（移植自旧 SegGPT model + service）
│       ├── api/                 Layer 2 Python API（稳定契约）
│       └── server/              Python server 预留目录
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

## Linux x86-64 Rust 运行镜像

Rust aarch64／Jetson 运行镜像需要实机验证。见 [#41](https://github.com/ycpss91255-lab/seggpt/issues/41)。

通过 Docker 构建运行镜像，并在独立的容器内运行 CPU 测试。测试使用仓库内的 golden fixture，运行时禁用网络。构建镜像需要网络。

```bash
just rust-runtime-image --no-cache
just rust-runtime-test --no-cache
```

在 WSL2 运行 GPU 冒烟测试前，将 `instance_n2.onnx` 放到 `SEGGPT_WORKSPACE` 内的模型目录。可以使用已有产物，或将权重放到工作区的 `model/seggpt_vit_large.pth` 后运行以下命令导出。

```bash
# SEGGPT_WORKSPACE must contain this checkout.
export SEGGPT_WORKSPACE=/path/to/workspace
just --justfile tools/spike/justfile onnx-build-image
just --justfile rust/justfile api-model instance 2
```

将模型目录传给冒烟测试。测试会在运行时挂载 ONNX，确认 GPU 空闲，再与 hmbb 预期掩码比较。通过条件为 mIoU > 0.9。

```bash
just rust-runtime-smoke "$SEGGPT_WORKSPACE/output/i39/models"
```

结果见 [Rust 运行镜像测量](rust-runtime.md)。

## 测试

详细测试清单见 [TEST.md](test/TEST.md)。

## 授权

Apache-2.0。见 [LICENSE](../LICENSE)。
