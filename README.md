# seggpt-rs

**[English](README.md)** | **[繁體中文](doc/README.zh-TW.md)** | **[简体中文](doc/README.zh-CN.md)** | **[日本語](doc/README.ja.md)**

## Architecture

SegGPT segments a target image using one or more reference images and their masks. Export the BAAI SegGPT ViT-Large checkpoint to ONNX for each mode and reference count. The Rust runtime handles preprocessing and postprocessing and uses ONNX Runtime (`ort`) with CUDA FP32 or a prebuilt TensorRT EP context. Its HTTP API returns raw masks, class IDs, inference latency, and GPU arena memory.

## Quick Start

On Linux x86-64, install Docker with Buildx, `just`, and `curl`. The quick start uses CPU. In a checkout of this repository, set `SEGGPT_WORKSPACE` to a workspace containing the checkout, `output/onnx/seggpt_n2.onnx`, and the hmbb PNGs in `data/testset`. The example uses two reference pairs.

```bash
export SEGGPT_WORKSPACE=/path/to/workspace
```

If you need to generate those inputs, put `seggpt_vit_large.pth` in `model/` and `DAVIS-2017-trainval-480p.zip` in `data/davis/` under that workspace, then run the following from the repository root.

```bash
just onnx-export-image
just onnx-export "$SEGGPT_WORKSPACE/model" "$SEGGPT_WORKSPACE/output"
just --justfile tools/spike/justfile onnx-build-image
just --justfile tools/spike/justfile onnx-testset
```

[ONNX export and FP32 golden](doc/onnx-export.md)

Build the x86-64 image, run the CPU tests, then start the HTTP service.

```bash
just build
just test
MODEL_DIR="$SEGGPT_WORKSPACE/output/onnx" just run instance 2
```

In another terminal, use the same workspace path and send the hmbb request. Wait for `/healthz` to return `{"status":"ok"}` before submitting it.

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

The response is saved to `http-mask.json`. With no model arguments, `just run` loads the Instance N=1 model. For request fields, TensorRT EP context startup, and CLI pixel comparison, see the HTTP API guide. [HTTP API](doc/rust-http.md)

`docker/` defines the SegGPT HTTP image. `just run` passes `--ep cpu` by default. Set `SEGGPT_HTTP_EP=cuda` to enable CUDA. On WSL2, `just run` detects `/dev/dxg` and mounts `/usr/lib/wsl` read-only. On other hosts it uses `--gpus all`. Set `SEGGPT_HTTP_GPU_FLAGS` to override the Docker GPU arguments. [WSL2 and TensorRT setup](doc/rust-http.md#tensorrt-epcontext) · [Base-managed Docker image guide (Traditional Chinese)](docker/README.md)

## CPU mode

Use `--ep cpu` with `seggpt-infer` or `seggpt-http` for acceptance testing without a GPU. On a Ryzen 9 5950X, inference with one reference pair took about 4.5 seconds per image, making this mode unsuitable for deployment. Prepare the evaluation data and PyTorch FP32 golden results before running the acceptance check. [CPU setup and measurements](doc/rust-cpu.md)

```bash
just cpu-accept
```

## Jetson AGX Orin

Jetson uses the dedicated L4T image in `rust/jetson/`, independent of the HTTP image in `docker/`. On JetPack 6 aarch64, place the checkout and models in the workspace described in the Jetson guide, then build the L4T container and Rust binaries. See the guide and issue for CUDA and TensorRT inference steps and measurements. [Jetson guide](doc/rust-jetson.md) · [seggpt-rs #11](https://github.com/ycpss91255-lab/seggpt-rs/issues/11)

```bash
just jetson-image
just jetson-build
```

## Accuracy and performance

On RTX 5070 Ti, Rust CUDA and TensorRT FP32 each reached ≥0.999 pixel agreement with PyTorch FP32 on 36/36 cases. The two-reference desktop sweep had median end-to-end times of 239.03 ms for CUDA and 204.76 ms for prebuilt TensorRT. The Jetson guide reports Orin accuracy and latency separately. [Desktop benchmark report](doc/rust-spike-report.md) · [Runtime image measurements](doc/rust-runtime.md)

## License

Apache-2.0. See [LICENSE](LICENSE).
