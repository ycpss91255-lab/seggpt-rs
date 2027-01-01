"""TensorRT 10 與 11 的比較順序，以及兩版對齊後的 trtexec 旗標。"""

IMAGES = {
    "trt10": "nvcr.io/nvidia/tensorrt@sha256:"
             "c8b988f569903dd76f316d0ced022cf9668b788161264123f9d18657061d3e42",
    "trt11": "nvcr.io/nvidia/tensorrt@sha256:"
             "5dc4ec725eef8a76c32358f3a5b2de11c474402973c4abf9554cf233d002b704",
}
VERSIONS = tuple(IMAGES)
# trtexec 11 預設強型別、spin-wait、CUDA Graph，並略過資料傳輸；10 的預設相反。
BUILD_FLAGS = {"trt10": ["--stronglyTyped"], "trt11": []}
# 和 seggpt_rs 傳給 TensorRT EP 的 2 GiB 上限相同，單位為 MiB。
LIMITED_WORKSPACE = "--memPoolSize=workspace:2048"
RUN_FLAGS = {
    "trt10": ["--useSpinWait"],
    "trt11": ["--noCudaGraph", "--includeDataTransfers"],
}


def rounds(kind, prompts, repeats):
    """每組是同一 N 的兩個版本，偶數輪對調先後。"""
    return [
        [(kind, n, repeat, version)
         for version in (VERSIONS if repeat % 2 else VERSIONS[::-1])]
        for repeat in range(1, repeats + 1) for n in prompts
    ]


def engine_name(step):
    kind, n, _, version = step
    return f"{version}{'-tf32' if kind.startswith('tf32') else ''}-n{n}.plan"


def arguments(step):
    kind, n, _, version = step
    # TF32 只作為對照，用來確認主要結果確實以 FP32 執行。
    tf32 = kind.startswith("tf32")
    kind = kind.removeprefix("tf32")
    engine = f"/engine/{engine_name(step)}"
    if kind in ("build", "diagnose", "limited"):
        output = ["--verbose"] if kind != "build" else [f"--saveEngine={engine}"]
        if kind == "limited":
            output.append(LIMITED_WORKSPACE)
        return [f"--onnx=/onnx/seggpt_n{n}.onnx", *([] if tf32 else ["--noTF32"]),
                "--builderOptimizationLevel=3",
                "--skipInference", *output, *BUILD_FLAGS[version]]
    duration = {"latency": 0, "sustain": 600}[kind]
    return [f"--loadEngine={engine}", "--iterations=100", f"--duration={duration}",
            "--warmUp=30000", "--percentile=50,90,99", "--exportTimes=/cell/times.json",
            *RUN_FLAGS[version]]
