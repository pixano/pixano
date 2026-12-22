<!---
# =================================
# Copyright: CEA-LIST/DIASI/SIALV
# Author : pixano@cea.fr
# License: CECILL-C
# =================================
--->

# pixano-inference-vllm

Vision-language models for Pixano Inference, served by [vLLM](https://docs.vllm.ai) and
distributed as a standalone plugin package. It serves the `vlm` capability.

vLLM runs on Linux with a GPU; on other platforms the package installs without it (so its
tests run everywhere), but the model cannot be loaded.

## Install

```bash
pip install pixano-inference[vllm]   # or: pip install pixano-inference-vllm
```

From the repository (`uv` also installs the core from it):

```bash
uv pip install "pixano-inference-vllm @ git+https://github.com/pixano/pixano#subdirectory=packages/pixano-inference/packages/pixano-inference-vllm"
# or, from a clone:  uv pip install ./packages/pixano-inference-vllm
```

## Use

```python
from pixano_inference.configs import DeploymentConfig, ModelConfig
from pixano_inference_vllm import VLLMVLMParams

models = [
    ModelConfig(
        name="qwen-vl",
        model_class="VLLMVLMModel",
        model_params=VLLMVLMParams(path="Qwen/Qwen2-VL-7B-Instruct", config={"max_model_len": 8192}),
        deployment=DeploymentConfig(num_gpus=1),
    ),
]
```

`config` is forwarded to `vllm.LLM`. Prompts must use the chat format, with images embedded
as `image_url` content parts.

The server reads the image of each part first, once, under its media policy, as it reads the
images of the other capabilities: it fetches an http(s) URL itself, and reads a `file:` URL whose
path is under its media roots (`PIXANO_INFERENCE_MEDIA_ROOTS`). vLLM then gets the image as a
`data:` URI, and fetches nothing. A value image (a depth map as a `.npy` file or a 16-bit PNG,
say) comes as the PNG of its gray image, on the range that its part carries as the key `range`
beside its `image_url` (with its `pixel_values`), else on the image's automatic range. An ordinary
image comes as the bytes that the server read, which vLLM decodes as it decodes those that it
fetches, and a `data:` URI as the part gave it. A host that the media policy refuses, a format
outside `PIXANO_INFERENCE_MEDIA_ALLOWED_IMAGE_FORMATS`, or an image over the byte or the pixel cap
of the policy fails the call, where 0.7.1 left the image to vLLM. Any other `file:` URL goes to
vLLM unread, for its own `allowed_local_media_path`.

## Development

The package is self-contained, with its own lock file:

```bash
cd packages/pixano-inference-vllm
uv sync
uv run pytest
```
