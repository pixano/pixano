# =================================
# Copyright: CEA-LIST/DIASI/SIALV
# Author : pixano@cea.fr
# License: CECILL-C
# =================================

"""Embedding I/O types.

A single capability that embeds **either** an image **or** text into a shared vector space
(CLIP-style), so image and text embeddings are directly comparable (text-to-image search).
"""

from pathlib import Path

from pydantic import model_validator

from .base import _BaseModel
from .nd_array import NDArrayFloat
from .value_images import ImageRead, PixelValues, ValueRange, check_aligned


class EmbeddingInput(_BaseModel):
    """Input for embedding computation.

    Exactly one of ``image`` or ``text`` must be provided. Either may be a single value or a
    list (batch). Images are passed by value (path/URL/base64/bytes) and resolved through the
    media security policy.

    ``pixel_values`` and ``range`` go with each image: one value for one image, and for a list of
    images a list as long, ``None`` for an image that has none.

    Attributes:
        image: Image(s) to embed (path, URL, base64, or raw bytes).
        text: Text(s) to embed.
        normalize: Whether to L2-normalize the output vectors (default True).
        pixel_values: The pixel values that the view of each image declares, for a value image.
        range: The range to read each value image on. Without it, the server takes its automatic range.
    """

    image: list[str | Path | bytes] | str | Path | bytes | None = None
    text: list[str] | str | None = None
    normalize: bool = True
    pixel_values: list[PixelValues | None] | PixelValues | None = None
    range: list[ValueRange | None] | ValueRange | None = None

    @model_validator(mode="after")
    def _check_exactly_one_modality(self) -> "EmbeddingInput":
        has_image = self.image is not None
        has_text = self.text is not None
        if has_image == has_text:
            raise ValueError("Provide exactly one of 'image' or 'text'.")
        check_aligned(self.image, "pixel_values", self.pixel_values)
        check_aligned(self.image, "range", self.range)
        return self


class EmbeddingOutput(_BaseModel):
    """Output for embedding computation.

    Attributes:
        embeddings: Embedding vectors as a ``[num_inputs, dim]`` array.
        dim: Dimensionality of each embedding vector.
        media: What the server read of each image, in order: the range taken and the size read of a
            value image. ``None`` for a text call, and from a model that does not say it.
    """

    embeddings: NDArrayFloat
    dim: int
    media: list[ImageRead] | None = None
