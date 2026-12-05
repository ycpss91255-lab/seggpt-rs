FROM python:3.11-slim AS exporter

RUN pip install --no-cache-dir torch==2.7.1 torchvision==0.22.1 \
      --index-url https://download.pytorch.org/whl/cpu \
 && pip install --no-cache-dir onnx==1.19.1 numpy==1.26.4 \
      opencv-python-headless==4.10.0.84 PyYAML==6.0.2 timm==0.9.7

WORKDIR /opt/seggpt/tools/onnx_export
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/opt/seggpt/tools/onnx_export \
    SEGGPT_WORKSPACE=/ \
    SEGGPT_CHECKPOINT=/checkpoint/seggpt_vit_large.pth \
    SEGGPT_MODEL_CONFIG=/checkpoint-config/seggpt_vit_large.yaml \
    SEGGPT_TESTSET=/testset \
    SEGGPT_OUTPUT=/output
COPY common.py export_onnx.py model.py torch_model.py torch_ref.py ./
ENTRYPOINT ["nice", "-n", "10", "python"]

FROM exporter AS test
RUN pip install --no-cache-dir pytest==8.4.2 onnxruntime==1.22.1
COPY *.py ./
COPY tests/ ./tests/
ENV OMP_NUM_THREADS=2
CMD ["-m", "pytest", "-p", "no:cacheprovider", "tests"]

FROM exporter AS final
