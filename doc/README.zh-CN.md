# seggpt-rs

**[English](../README.md)** | **[繁體中文](README.zh-TW.md)** | **[简体中文](README.zh-CN.md)** | **[日本語](README.ja.md)**

## 架构

SegGPT 使用一组或多组参考图像和掩码分割目标图像。按模式和参考组数将 BAAI SegGPT ViT-Large 权重导出为 ONNX。Rust 执行预处理和后处理，通过 ONNX Runtime（`ort`）使用 CUDA FP32 或预构建的 TensorRT EP context。HTTP API 返回原始掩码、类别 ID、推理延迟和 GPU arena 内存用量。

## 快速开始

Linux x86-64 需要 Docker（含 Buildx）、`just` 和 `curl`。快速开始使用 CPU。将 `SEGGPT_WORKSPACE` 设为包含克隆目录的工作区，并准备好 `output/onnx/seggpt_n2.onnx` 和 `data/testset` 下的 hmbb PNG。示例使用两组参考图像和掩码。

```bash
export SEGGPT_WORKSPACE=/path/to/workspace
```

如需生成这些文件，将 `seggpt_vit_large.pth` 放在工作区的 `model/`，并将 `DAVIS-2017-trainval-480p.zip` 放在 `data/davis/`，然后从仓库根目录执行以下命令。

```bash
just onnx-export-image
just onnx-export "$SEGGPT_WORKSPACE/model" "$SEGGPT_WORKSPACE/output"
just --justfile tools/spike/justfile onnx-build-image
just --justfile tools/spike/justfile onnx-testset
```

[ONNX 导出与 FP32 golden](onnx-export.md)

构建 x86-64 镜像、运行 CPU 测试，然后启动 HTTP 服务。

```bash
just build
just test
MODEL_DIR="$SEGGPT_WORKSPACE/output/onnx" just run instance 2
```

在另一个终端使用相同的工作区路径。等 `/healthz` 返回 `{"status":"ok"}` 后，再发送 hmbb 请求。

```bash
export SEGGPT_WORKSPACE=/path/to/workspace
TESTSET="$SEGGPT_WORKSPACE/data/testset"
curl --fail-with-body --silent --show-error http://127.0.0.1:8888/healthz
curl --fail-with-body --silent --show-error http://127.0.0.1:8888/infer \
    -F "target=@$TESTSET/hmbb_3.png" \
    -F "refs=@$TESTSET/hmbb_1.png" -F "refs=@$TESTSET/hmbb_2.png" \
    -F "masks=@$TESTSET/hmbb_1_mask.png" -F "masks=@$TESTSET/hmbb_2_mask.png" \
    -o http-mask.json
```

响应写入 `http-mask.json`。省略模型组合时，`just run` 默认加载 Instance N=1 模型。HTTP API 文档包含请求字段、TensorRT EP context 启动方式和 CLI 逐像素比对。 [HTTP API](rust-http.md)

SegGPT HTTP 镜像由 `docker/` 定义。`just run` 默认传入 `--ep cpu`。设置 `SEGGPT_HTTP_EP=cuda` 启用 CUDA。在 WSL2 上，`just run` 会检测 `/dev/dxg`，并以只读方式挂载 `/usr/lib/wsl`。其他主机使用 `--gpus all`。可用 `SEGGPT_HTTP_GPU_FLAGS` 覆盖 Docker GPU 参数。 [WSL2 和 TensorRT 设置](rust-http.md#tensorrt-epcontext) · [base Docker 镜像指南（繁体中文）](../docker/README.md)

## CPU 模式

`seggpt-infer` 和 `seggpt-http` 可用 `--ep cpu` 进行无 GPU 验收。在 Ryzen 9 5950X 上，使用一组参考图和掩码时，纯推理每张约需 4.5 秒，不适合部署。运行验收前，请先准备测试数据和 PyTorch FP32 golden 结果。[CPU 设置与实测](rust-cpu.md)

```bash
just cpu-accept
```

## Jetson AGX Orin

Jetson 使用 `rust/jetson/` 的 L4T 镜像，与 `docker/` 的 HTTP 镜像各自独立。在 JetPack 6 aarch64 上，按照 Jetson 文档准备克隆目录和模型，再构建 L4T 容器和 Rust 可执行文件。CUDA、TensorRT 的运行方式和实机测量见 Jetson 文档与 #11。 [Jetson](rust-jetson.md) · [seggpt-rs #11](https://github.com/ycpss91255-lab/seggpt-rs/issues/11)

```bash
just jetson-image
just jetson-build
```

## 精度与性能

在 RTX 5070 Ti 上，Rust CUDA 和 TensorRT FP32 对比 PyTorch FP32，均有 36/36 个用例的掩码像素一致率达到 ≥0.999。桌面端双参考 sweep 的端到端中位数为 CUDA 239.03 ms、预构建 TensorRT 204.76 ms。Orin 的精度及延迟另见 Jetson 文档。 [桌面端测量报告](rust-spike-report.md) · [运行镜像测量](rust-runtime.md)

## 许可证

Apache-2.0. 参见 [LICENSE](../LICENSE).
