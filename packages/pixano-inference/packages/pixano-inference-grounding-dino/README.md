<!---
# =================================
# Copyright: CEA-LIST/DIASI/SIALV
# Author : pixano@cea.fr
# License: CECILL-C
# =================================
--->

# pixano-inference-grounding-dino

[Grounding DINO](https://huggingface.co/docs/transformers/model_doc/grounding-dino) zero-shot
(open-vocabulary) object detection for Pixano Inference, distributed as a standalone plugin
package built on Hugging Face Transformers. It serves the `detection` capability.

## Install

```bash
pip install pixano-inference[grounding-dino]   # or: pip install pixano-inference-grounding-dino
```

From the repository (`uv` also installs the core from it):

```bash
uv pip install "pixano-inference-grounding-dino @ git+https://github.com/pixano/pixano#subdirectory=packages/pixano-inference/packages/pixano-inference-grounding-dino"
# or, from a clone:  uv pip install ./packages/pixano-inference-grounding-dino
```

Installing the package is enough: the server discovers `GroundingDINOModel` through its
`pixano_inference.models` entry point.

## Use

```python
from pixano_inference.configs import DeploymentConfig, ModelConfig
from pixano_inference_grounding_dino import GroundingDINOParams

models = [
    ModelConfig(
        name="grounding-dino",
        model_class="GroundingDINOModel",
        model_params=GroundingDINOParams(path="IDEA-Research/grounding-dino-tiny"),
        deployment=DeploymentConfig(num_gpus=1),
    ),
]
```

Requests must provide `classes` (the text prompt); `box_threshold` and `text_threshold`
filter the detections. Grounding DINO is trained on photos: a value image (a depth map as a
`.npy` file or a 16-bit PNG, say) reaches it as a gray image, on the `range` of the request, else
on the image's automatic range.

## Development

The package is self-contained, with its own lock file:

```bash
cd packages/pixano-inference-grounding-dino
uv sync
uv run pytest
```
