# 兩個映像共用最後一段的基底（CUDA 13.4.1、cuDNN 9.26.0、Ubuntu 24.04），
# 只差 TENSORRT（trt10 或 trt11）選用的 NVIDIA 官方 deb。
ARG TENSORRT=trt10

FROM scratch AS trt10
ADD --checksum=sha256:2532bb3d28fa746602f019e21e60a36342241eccd06abb0c3484ee54cf83241e https://developer.download.nvidia.com/compute/cuda/repos/ubuntu2404/sbsa/libnvinfer10_10.16.1.11-1+cuda13.2_arm64.deb /
ADD --checksum=sha256:ceffd1465bb2bdc8d837a7de582509c2e9d6a55642be82eb1ca22b2e1000c853 https://developer.download.nvidia.com/compute/cuda/repos/ubuntu2404/sbsa/libnvinfer-lean10_10.16.1.11-1+cuda13.2_arm64.deb /
ADD --checksum=sha256:80539d8bece86ddefeeae92ef826f9ec22f02840586d7950cac6e1d4cabf4675 https://developer.download.nvidia.com/compute/cuda/repos/ubuntu2404/sbsa/libnvinfer-plugin10_10.16.1.11-1+cuda13.2_arm64.deb /
ADD --checksum=sha256:c3ff420ccdcb0e7c256b748dc94ce2e24f94b07fd0ef97ce9f337fcdf01c6297 https://developer.download.nvidia.com/compute/cuda/repos/ubuntu2404/sbsa/libnvinfer-vc-plugin10_10.16.1.11-1+cuda13.2_arm64.deb /
ADD --checksum=sha256:672ba4a7b412b1b5dd2c877f435df868289a6555b5f49752e31f0231bd167a88 https://developer.download.nvidia.com/compute/cuda/repos/ubuntu2404/sbsa/libnvinfer-dispatch10_10.16.1.11-1+cuda13.2_arm64.deb /
ADD --checksum=sha256:f891b161b85ae2e1df831473fd9102f290ced2c7998ce5d5983f989f4da27422 https://developer.download.nvidia.com/compute/cuda/repos/ubuntu2404/sbsa/libnvonnxparsers10_10.16.1.11-1+cuda13.2_arm64.deb /
ADD --checksum=sha256:676233e24ba408a954799424a3c6e66913b8d5366aa99afebff166b75c3e560f https://developer.download.nvidia.com/compute/cuda/repos/ubuntu2404/sbsa/libnvinfer-bin_10.16.1.11-1+cuda13.2_arm64.deb /

FROM scratch AS trt11
ADD --checksum=sha256:0e531e639965fb336f2558a5ffe1805923dab6ccfdfc1cc70ff33a5911359e8a https://developer.download.nvidia.com/compute/cuda/repos/ubuntu2404/sbsa/libnvinfer11_11.4.0.106-1+cuda13.4_arm64.deb /
ADD --checksum=sha256:60f49b9462216fd9dd4a05c43cf729f415dcbbea337b6e68cdd11ae4c4765a7a https://developer.download.nvidia.com/compute/cuda/repos/ubuntu2404/sbsa/libnvinfer-lean11_11.4.0.106-1+cuda13.4_arm64.deb /
ADD --checksum=sha256:6990af2f96a649c94e9db2f5e665f35ab56519e8fbc1c80765dd980b2032cf7c https://developer.download.nvidia.com/compute/cuda/repos/ubuntu2404/sbsa/libnvinfer-plugin11_11.4.0.106-1+cuda13.4_arm64.deb /
ADD --checksum=sha256:c1f3eea62fcebcce7fcf9d66e81d6f09540b1247d8a453abacb7552ac6cc212d https://developer.download.nvidia.com/compute/cuda/repos/ubuntu2404/sbsa/libnvinfer-vc-plugin11_11.4.0.106-1+cuda13.4_arm64.deb /
ADD --checksum=sha256:58586913ca0d62c7ccd08c67e99845e5cd41d0695c077837a99f8afb1a12b176 https://developer.download.nvidia.com/compute/cuda/repos/ubuntu2404/sbsa/libnvinfer-dispatch11_11.4.0.106-1+cuda13.4_arm64.deb /
ADD --checksum=sha256:53713838f8d33cc97bb46b9bcc0f28e6fd9ebcf338ac2553ed679cd28ead46c7 https://developer.download.nvidia.com/compute/cuda/repos/ubuntu2404/sbsa/libnvonnxparsers11_11.4.0.106-1+cuda13.4_arm64.deb /
ADD --checksum=sha256:84a25b1a16bbf78bd296ec4f7152bb7555bd090004b77a3d0782fcbf4b501c16 https://developer.download.nvidia.com/compute/cuda/repos/ubuntu2404/sbsa/libnvinfer-bin_11.4.0.106-1+cuda13.4_arm64.deb /

FROM ${TENSORRT} AS packages

# 來源標籤：13.4.1-cudnn-devel-ubuntu24.04（arm64）。
FROM docker.io/nvidia/cuda@sha256:077d0fd10ecd9c6c308b7e74f33b012a76ceccdaa82ef311c33fb6048019eaf1
# 用 dpkg 而不用 apt：只安裝列出的檔案，不會解析或升級其他套件。
RUN --mount=type=bind,from=packages,target=/packages \
    dpkg --install /packages/*.deb && rm -f /var/log/dpkg.log /var/log/alternatives.log
