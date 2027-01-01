# TensorRT 10 與 11 比較工具

在 Jetson AGX Orin 上，以兩個只差 TensorRT 的容器對同一份 ONNX 執行 `trtexec`。只需要主機的 Python 標準函式庫與 Docker（GPU 以 CDI 提供），不安裝任何東西。

```bash
# 在 Jetson 的 repo 根目錄執行；<onnx> 內要有 seggpt_n{1,2,4,8}.onnx
# 建置兩個映像並逐檔比對；有 TensorRT 以外的差異時結束碼為 1
python3 -B -m tools.trt_compare.images <jetson-workspace>/i47/raw/images

python3 -B -m tools.trt_compare.runner build   --workspace <jetson-workspace> --onnx <onnx>
python3 -B -m tools.trt_compare.runner latency --workspace <jetson-workspace> --onnx <onnx>
python3 -B -m tools.trt_compare.runner sustain --workspace <jetson-workspace> --onnx <onnx> --prompts 1 --repeats 2
# 以 seggpt_rs 相同的 2 GiB workspace 上限重建，保留 verbose log
python3 -B -m tools.trt_compare.runner limited  --workspace <jetson-workspace> --onnx <onnx> --repeats 1
# 開啟 TF32 的對照，確認主要結果以 FP32 執行
python3 -B -m tools.trt_compare.runner tf32build   --workspace <jetson-workspace> --onnx <onnx> --prompts 1 --repeats 1
python3 -B -m tools.trt_compare.runner tf32latency --workspace <jetson-workspace> --onnx <onnx> --prompts 1
# 建置失敗時，另外保留 verbose log
python3 -B -m tools.trt_compare.runner diagnose --workspace <jetson-workspace> --onnx <onnx> --prompts 8 --repeats 1

python3 -B -m tools.trt_compare.outputs --workspace <jetson-workspace>

python3 -B -m tools.trt_compare.summary <jetson-workspace>/i47/raw > summary.json
python3 -B -m tools.trt_compare.options <jetson-workspace>/i47/raw > <jetson-workspace>/i47/raw/options.json
python3 -B -m tools.trt_compare.public_data <jetson-workspace>/i47/raw data.tar.gz --omit <主機名稱>
```

- 兩個映像用同一份 `image/Dockerfile`：基底以 digest 固定（CUDA 13.4.1、cuDNN 9.26.0、Ubuntu 24.04），再以 `dpkg` 安裝固定雜湊的 NVIDIA 官方 deb，不經過 apt，所以不會帶入其他套件。CUDA 13.4 符合兩版的官方相容範圍。
- 映像建置與比對會大量使用 CPU 與磁碟，執行前要自行取得量測鎖。
- 每輪兩個版本都跑，偶數輪對調先後。已有 `result.json` 的格子會略過，中斷後可直接重跑。
- 每輪都先取得 `<jetson-workspace>/cache/measure.lock`，結束即釋放。
- 彙整的 `groups` 各欄是該組各格的 `average`／`min`／`max`。`tj_max_c` 先取每格的 Tj 最高值，所以整組的最高溫度是 `tj_max_c.max`，`tj_max_c.average` 則是各格最高值的平均。
- 延遲取 `trtexec` 的 `latencyMs`，也就是 H2D、compute、D2H 三段相加。
- 兩版旗標的對齊方式寫在 `protocol.py`。
- `options.json` 逐項列出兩版相同（`same`）、值不同（`different`）及單版才有（`only`）的選項。同一 kind 下結果一致的格子合併列在 `cells`。建置時略過推論，`inactive_sections` 標示不生效的區塊。

測試：

```bash
python3 -B -m unittest tools.trt_compare.tests.test_{protocol,runner,summary,public_data,outputs,images,options}
```
