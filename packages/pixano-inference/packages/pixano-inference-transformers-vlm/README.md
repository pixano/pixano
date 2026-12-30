<!---
# =================================
# Copyright: CEA-LIST/DIASI/SIALV
# Author : pixano@cea.fr
# License: CECILL-C
# =================================
--->

# pixano-inference-transformers-vlm

Vision-language models (visual question answering, captioning) for Pixano Inference, served
through Hugging Face Transformers and distributed as a standalone plugin package. It serves
the `vlm` capability.

LLaVA, LLaVA-NeXT and LLaVA-NeXT-Video checkpoints are loaded with their dedicated classes
(selected from `model_type`, or from the checkpoint path); anything else loads through
`AutoModelForImageTextToText`.

## Install

```bash
pip install pixano-inference[transformers-vlm]   # or: pip install pixano-inference-transformers-vlm
```

From the repository (`uv` also installs the core from it):

```bash
uv pip install "pixano-inference-transformers-vlm @ git+https://github.com/pixano/pixano#subdirectory=packages/pixano-inference/packages/pixano-inference-transformers-vlm"
# or, from a clone:  uv pip install ./packages/pixano-inference-transformers-vlm
```

## Use

```python
from pixano_inference.configs import DeploymentConfig, ModelConfig
from pixano_inference_transformers_vlm import TransformersVLMParams

models = [
    ModelConfig(
        name="llava",
        model_class="TransformersVLMModel",
        model_params=TransformersVLMParams(path="llava-hf/llava-1.5-7b-hf", config={"dtype": "bfloat16"}),
        deployment=DeploymentConfig(num_gpus=1),
    ),
]
```

The models are trained on photos: a value image (a depth map as a `.npy` file or a 16-bit PNG,
say) reaches them as a gray image, on its `range`, else on the image's automatic range. An image
of `images` takes the `pixelValues` and the `range` of the same place in their lists, and the
image of a message those of its content part, as the keys `pixel_values` and `range` beside its
`image_url`.

## Development

The package is self-contained, with its own lock file:

```bash
cd packages/pixano-inference-transformers-vlm
uv sync
uv run pytest
```
