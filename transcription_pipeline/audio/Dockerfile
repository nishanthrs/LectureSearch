# FROM ubuntu:22.04
ARG CUDA_IMAGE="12.1.1-devel-ubuntu22.04"
FROM nvidia/cuda:${CUDA_IMAGE}

# Install Ubuntu and CUDA pkgs: https://fly.io/docs/gpus/getting-started-gpus/#installing-nvidia-libraries
# TODO: CUBLAS is not installed when downloading CUDA for some reason; fix it! Otherwise, can't get llama.cpp (LLMs) to run with GPU support
RUN apt update -q \
    && apt install -y ca-certificates cmake gcc-11 g++-11 git parallel wget ffmpeg python3.10 python3-pip
# && wget -qO /cuda-keyring.deb https://developer.download.nvidia.com/compute/cuda/repos/ubuntu2204/x86_64/cuda-keyring_1.1-1_all.deb \
# && dpkg -i /cuda-keyring.deb \
# && apt update -q \
# && apt install -y cuda-nvcc-12-2 libcublas-12-2 libcudnn8 cuda-libraries-12-2

RUN echo "CUDA has CUBLAS: $(ls /usr/local/cuda-12.2/include | grep cublas)"

# Install pip pkgs to run python script to download, transcribe, and upload videos
WORKDIR /app
COPY . .

ENV CUDA_DOCKER_ARCH=all
ENV LLAMA_CUBLAS=1
RUN pip install -r requirements.txt \
    && pip install flash-attn --no-build-isolation \
    # Put CUDACXX=/usr/local/cuda-12.2/bin/nvcc at beginning of next cmd 
    && CMAKE_ARGS="-DLLAMA_CUBLAS=on -DCMAKE_CUDA_ARCHITECTURES=native" FORCE_CMAKE=1 pip install llama-cpp-python --no-cache-dir --force-reinstall --upgrade

CMD ["python3", "transcribe_yt_videos.py"]
