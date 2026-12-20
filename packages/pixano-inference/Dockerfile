# syntax=docker/dockerfile:1

# Multi-stage build for Pixano Inference.
#
# The core is framework-free; models are separate packages (packages/pixano-inference-*),
# each bringing its own framework. The default image is a GPU-capable server bundling the
# SAM2, Grounding DINO and Transformers VLM packages on the PyTorch runtime. GPU access at
# runtime is provided by the host driver via the NVIDIA Container Toolkit, so no CUDA base
# image is needed — the CUDA-enabled torch wheels are self-contained.
#
# Build args let you produce variants:
#   TORCH_INDEX_URL   torch wheel index; set empty to skip it (framework-free image, or let the
#                     model packages pull torch from PyPI), or https://download.pytorch.org/whl/cpu
#                     for a CPU torch build.
#   MODEL_PACKAGES    model packages to bundle: space-separated directory names under packages/;
#                     empty for a framework-free image. pixano-inference-sam also brings the
#                     git-only sam-2 library.
#   EXTRA_PACKAGES    extra requirement specs installed alongside: private model packages
#                     from a git URL or an index, e.g. "my-model@git+https://…", with no
#                     spaces around the @ since the list is split on spaces. They
#                     resolve pixano-inference from this build; add
#                     ./packages/pixano-inference-torch if they need the torch helpers.
#   INSTALL_EXAMPLE   "true" to bundle the framework-free numpy example plugin.
#
# Examples:
#   docker build -t pixano-inference .                                   # GPU (default)
#   docker build --build-arg TORCH_INDEX_URL=https://download.pytorch.org/whl/cpu -t pixano-inference:cpu .
#   docker build --build-arg MODEL_PACKAGES="pixano-inference-clip" -t pixano-inference:clip .

ARG PYTHON_VERSION=3.11

# --- Builder ----------------------------------------------------------------------------
FROM python:${PYTHON_VERSION}-slim AS builder

ARG TORCH_INDEX_URL=https://download.pytorch.org/whl/cu124
ARG MODEL_PACKAGES="pixano-inference-sam pixano-inference-grounding-dino pixano-inference-transformers-vlm"
ARG EXTRA_PACKAGES=""
ARG INSTALL_EXAMPLE=false

RUN apt-get update \
    && apt-get install -y --no-install-recommends git build-essential \
    && rm -rf /var/lib/apt/lists/*

# uv build tool. Pin to a released tag/digest for fully reproducible production builds.
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
ENV UV_LINK_MODE=copy

RUN uv venv /opt/venv
ENV VIRTUAL_ENV=/opt/venv PATH="/opt/venv/bin:$PATH"

WORKDIR /build
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
COPY packages ./packages
COPY examples ./examples

# Pin the sam-2 source to a known-good commit for reproducibility.
ARG SAM2_REF=2b90b9f5ceec907a1c18123530e92e794ad901a4

RUN --mount=type=cache,target=/root/.cache/uv \
    set -eux; \
    # Install torch AND torchvision from the same index so the CPU/cu124 selection is honoured
    # for both and their CUDA builds stay ABI-coherent (torchvision is required by
    # transformers and sam-2). Below 2.16, which removed torch.jit.script: sam-2 calls it.
    if [ -n "${TORCH_INDEX_URL}" ]; then uv pip install "torch<2.16" torchvision --index-url "${TORCH_INDEX_URL}"; fi; \
    # The local packages (core, torch helpers, models) point at each
    # other through [tool.uv.sources] path entries, which uv would install EDITABLE (paths into
    # /build, lost once the runtime stage copies only /opt/venv). --no-sources installs them as
    # regular packages instead; listing them all on one command line lets each satisfy the
    # others' requirements. The core is installed with its server extra (the base install is
    # the client and the model API only); `set -f` keeps the shell from globbing the brackets.
    set -f; \
    reqs=".[server]"; \
    if [ -n "${MODEL_PACKAGES}" ]; then reqs="${reqs} ./packages/pixano-inference-torch"; fi; \
    for pkg in ${MODEL_PACKAGES}; do reqs="${reqs} ./packages/${pkg}"; done; \
    # sam-2 calls torch.jit.script, which torch 2.16 removed: torch is capped here too, for an
    # image that takes it from PyPI (an empty TORCH_INDEX_URL).
    case " ${MODEL_PACKAGES} " in \
        *" pixano-inference-sam "*) reqs="${reqs} sam-2@git+https://github.com/facebookresearch/sam2.git@${SAM2_REF} torch<2.16";; \
    esac; \
    if [ "${INSTALL_EXAMPLE}" = "true" ]; then reqs="${reqs} ./examples/numpy_detector"; fi; \
    uv pip install --no-sources ${reqs} ${EXTRA_PACKAGES}

# --- Runtime ----------------------------------------------------------------------------
FROM python:${PYTHON_VERSION}-slim AS runtime

# curl for the healthcheck; libgl/libglib for image/vision libraries; g++ so torch.compile
# (TorchInductor) can build its host glue at inference time; git so a derived image can
# `pip install` a model package from a (private) repository.
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl git libgl1 libglib2.0-0 gcc g++ \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 1000 pixano \
    && mkdir -p /data/hf \
    && chown -R pixano:pixano /data

COPY --from=builder /opt/venv /opt/venv
ENV VIRTUAL_ENV=/opt/venv \
    PATH="/opt/venv/bin:$PATH" \
    HF_HOME=/data/hf \
    PYTHONUNBUFFERED=1

VOLUME /data
EXPOSE 7463
USER pixano

# start-period covers a cold first boot (HF weight download + model load can take minutes;
# the app allows up to 600s per model deploy).
HEALTHCHECK --interval=30s --timeout=5s --start-period=600s --retries=3 \
    CMD curl -fsS http://localhost:7463/health || exit 1

ENTRYPOINT ["pixano-inference"]
CMD ["--host", "0.0.0.0", "--port", "7463"]
