FROM seggpt-jetson:i11
RUN python3 -m pip install --no-cache-dir numpy==1.26.4 onnx==1.17.0
ENV ORT_DYLIB_PATH=/usr/local/lib/python3.10/dist-packages/onnxruntime/capi/libonnxruntime.so.1.24.0 \
    NVIDIA_TF32_OVERRIDE=0 PYTHONDONTWRITEBYTECODE=1
