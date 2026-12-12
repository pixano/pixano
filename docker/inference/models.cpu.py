# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

r"""Models served by the local-mode inference: an embedding model, a detector, a segmenter and a tracker, on CPU.

Mounted into the `pixano-inference` container by `docker-compose.inference.yml`, and passed with
`--config` to a server started by hand (last paragraph). It lives in this repository, not in
pixano-inference, because it describes what *this* stack needs to be demonstrable on a machine
with no GPU — a deployment's own choice of models is its own file.

MobileCLIP2-S2 is small enough to run on CPU at a usable pace, about three images per second.
Its weights are fetched once on first load and cached in the inference's persistent volume.

YOLO26n is the smallest Ultralytics detector, trained on the 80 COCO classes. Ultralytics is
AGPL-3.0 (see docker-compose.inference.yml): a demonstration choice, which Pixano does not
depend on — nothing in Pixano names this model.

SAM 2.1 tiny serves twice. Its image predictor turns the boxes already on an image into masks;
batch segmentation jobs and the interactive smart-segment tool share it. Its video predictor
follows an object a person annotated on a video's frame through the frames after it, for the
tracking job. It took the place of SAM 2.1 small, a second image checkpoint, on 2026-11-05: the
8 CPUs had no room for a fifth model. Code and checkpoints are Apache-2.0. The weights come from
huggingface.co on first load and are cached under HF_HOME (the persistent volume in the
container), not under PIXANO_INFERENCE_WEIGHTS_DIR. Each replica holds about 1.5 GiB of memory,
2 GiB at peak.

Every model listed must load for the server to start. A missing plugin fails the list itself;
with strict startup, the server's default, so do weights that cannot be fetched or CPUs that
cannot be reserved.

Run by hand, without Docker, the server is a checkout of pixano-inference at v0.7.1, the release
Pixano's client requires, with the plugins this list needs installed into its environment. From
the root of this repository, with /srv/pixano replaced by where your files live:

    git clone https://github.com/pixano/pixano-inference.git ../pixano-inference
    cd ../pixano-inference && git checkout v0.7.1 && uv sync
    uv pip install --python .venv/bin/python \
      ./packages/pixano-inference-sam ./packages/pixano-inference-clip ./examples/yolo \
      "sam-2 @ git+https://github.com/facebookresearch/sam2.git@2b90b9f5ceec907a1c18123530e92e794ad901a4" \
      "ultralytics==8.4.160"
    cd -
    PIXANO_INFERENCE_MEDIA_ROOTS=/srv/pixano/data/media \
    PIXANO_INFERENCE_WEIGHTS_DIR=/srv/pixano/inference-weights \
      uv run --directory ../pixano-inference pixano-inference \
      --host 127.0.0.1 --port 7463 --config "$PWD/docker/inference/models.cpu.py"

sam-2 is the commit pixano-inference's Dockerfile pins (SAM2_REF), Ultralytics the version
docker-compose.inference.yml pins. The interpreter is named because `uv pip` would otherwise
install into an activated environment. PIXANO_INFERENCE_MEDIA_ROOTS is the directory under which
the server accepts media by path: the storage the worker reads under PIXANO_MEDIA_ROOT, and the
same directory as the worker's PIXANO_INFERENCE_MEDIA_ROOT, into which the worker translates each
path before a call. PIXANO_INFERENCE_WEIGHTS_DIR is a writable directory for YOLO's weights. The
CLIP and SAM weights are cached under HF_HOME, ~/.cache/huggingface unless set. The first start
downloads them: wait for /health to answer. On fewer CPUs than the list reserves,
--no-strict-startup starts the server with the models that fit, placed in list order: on six or
seven, sam2.1-tiny-video is left out.
"""

import os
from pathlib import Path

from pixano_inference.configs import DeploymentConfig, ModelConfig


# Ray reserves these for each model's one replica; two cores each keep a laptop responsive.
CLIP_CPUS = 2
YOLO_CPUS = 2

# Two CPUs for each SAM 2.1 replica: Ray gives a replica as many threads as it reserves CPUs for
# it, and a call's cost follows the thread count. Measured natively on macOS, on 2026-10-07 on an
# M1 Pro (8 cores, 16 GB) under other load: 1.6 to 2.0 s per image on one thread, 1.0 to 1.2 s on
# two, small 10 to 20 % slower than tiny. Measured on 2026-10-09 inside the compose's inference
# container (Docker Desktop on that machine, arm64, 8 CPUs; tiny, three boxes on a 224 × 224
# image): 10.7 s per call on one thread, about 6 s on two, 3.7 s on four; and through the server
# with one CPU each, 13 s for tiny and 14 s for small; with two each, 7 s and 7.8 s. Two each put
# the four models at all 8 CPUs the stack requires of Docker (CLIP 2 + YOLO 2 + SAM 2 × 2); four
# each would need 12. The video predictor takes 15 to 29 s a frame on its two, as the machine is
# loaded (measured on 2026-11-05 and 06 in the container): the tracking job sends a video sixteen
# frames at a time. Ray's reservation is a count, not a pinning: the app, the worker and PostgreSQL
# still share the CPUs. A replica answers one call at a time, and a worker keeps at most its
# concurrency of them queued, 4 by default: in the container a queued segmentation call then
# waits at most about 4 × 7 s = 28 s, its own included, under the 60 s the server gives it with
# its queue time.
SAM_CPUS = 2

# Sam2ImageModel's defaults, bfloat16 and torch.compile, are meant for a GPU. Compiling makes
# the first call slow, which on CPU risks the request timeout (pixano-inference's own Docker
# config turns it off too), and float32 is what SAM was measured with on CPU. No timeout_s
# either: segmentation keeps the server's default, 60 s per call with its queue time, above the
# longest wait a worker's calls make (above).
SAM_CPU_PARAMS = {"torch_dtype": "float32", "compile": False}

# What the server gives a tracking call, its time queued on the replica included: ten minutes by
# default. A window of sixteen frames takes four to eight minutes on CPU, and a worker keeps up to
# four calls in flight, one per video, which the replica answers one after the other: half an hour
# lets the fourth through up to about 28 s a frame; at the slowest pace measured, 29 s, it could
# still be answered 504, and its video goes back to the queue. Measured on 2026-11-06: a call queued
# behind another one ran past ten minutes and was answered 504, while the replica went on computing it.
TRACKING_TIMEOUT_S = 1800.0

# Where YOLO fetches its weights on first load, and finds them afterwards. In the container,
# the inference's persistent volume; run by hand, any writable directory.
WEIGHTS_DIR = Path(os.environ.get("PIXANO_INFERENCE_WEIGHTS_DIR", "/data"))

models = [
    ModelConfig(
        name="clip",
        model_class="OpenClipEmbeddingModel",
        model_params={"path": "MobileCLIP2-S2", "pretrained": "dfndr2b", "compile": False},
        deployment=DeploymentConfig(num_gpus=0, num_cpus=CLIP_CPUS, min_replicas=1, max_replicas=1),
    ),
    ModelConfig(
        name="yolo26n",
        model_class="YOLOModel",
        model_params={"path": str(WEIGHTS_DIR / "yolo" / "yolo26n.pt")},
        deployment=DeploymentConfig(num_gpus=0, num_cpus=YOLO_CPUS, min_replicas=1, max_replicas=1),
    ),
    ModelConfig(
        name="sam2.1-tiny",
        model_class="Sam2ImageModel",
        model_params={"path": "facebook/sam2.1-hiera-tiny", **SAM_CPU_PARAMS},
        deployment=DeploymentConfig(num_gpus=0, num_cpus=SAM_CPUS, min_replicas=1, max_replicas=1),
    ),
    # Without the optimisations meant for a GPU, as for images: no compilation, and no VOS-optimised
    # predictor, which compiles too.
    ModelConfig(
        name="sam2.1-tiny-video",
        model_class="Sam2VideoModel",
        model_params={"path": "facebook/sam2.1-hiera-tiny", **SAM_CPU_PARAMS, "vos_optimized": False},
        deployment=DeploymentConfig(
            num_gpus=0, num_cpus=SAM_CPUS, min_replicas=1, max_replicas=1, timeout_s=TRACKING_TIMEOUT_S
        ),
    ),
]
