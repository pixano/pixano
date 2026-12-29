# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The small pictures of an ordinary image, as Pixano made them before it painted value images.

Copies of the code that made them before PM-215: the stored preview (`_generate_preview`), a sized
thumbnail of the preview route (`_resize_from_blob`), a thumbnail of the plan of an import
(`thumbnail_data_url`) and the dataset's mosaic (`pixano.datasets.contents.make_preview`). An ordinary image keeps
these pictures byte for byte: only value images are painted (DATA-61).
"""

import base64
import io
from pathlib import Path

import PIL.Image

from pixano.features.utils.image import create_mosaic


def stored_preview(pil_image: PIL.Image.Image) -> bytes:
    """The stored preview: a PNG of at most 64 × 64 pixels."""
    pil_image.draft("RGB", (64, 64))
    thumb = pil_image.copy()
    thumb.thumbnail((64, 64))
    buf = io.BytesIO()
    thumb.save(buf, format="PNG")
    return buf.getvalue()


def sized_thumbnail(blob: bytes, size: int) -> bytes:
    """A thumbnail of the preview route: a JPEG that fits in a square of `size`."""
    image = PIL.Image.open(io.BytesIO(blob))
    image.thumbnail((size, size))
    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, format="JPEG", quality=85)
    return buffer.getvalue()


def plan_thumbnail(path: Path, size: int = 64) -> str:
    """A thumbnail of the plan of an import: a data URL of a JPEG."""
    with PIL.Image.open(path) as image:
        image.thumbnail((size, size))
        buffer = io.BytesIO()
        image.convert("RGB").save(buffer, format="JPEG")
    return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


def mosaic(blobs: list[bytes]) -> bytes:
    """The dataset's mosaic, as `make_preview` makes it for the catalogue: a JPEG of 350 × 150 pixels."""
    pictures = []
    for blob in blobs:
        picture = PIL.Image.open(io.BytesIO(blob))
        picture.draft("RGB", (350, 150))
        pictures.append(picture.convert("RGB"))
    jpeg = io.BytesIO()
    create_mosaic(pictures, (350, 150)).save(jpeg, "JPEG")
    return jpeg.getvalue()
