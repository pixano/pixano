# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

from __future__ import annotations

import io
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse
from urllib.request import urlopen

import PIL.Image
import shortuuid
from PIL.Image import Image as PILImage

from pixano.features.utils.image import image_to_base64
from pixano.utils import issubclass_strict

from .view import View


if TYPE_CHECKING:
    from pixano.datasets.pixel_values import PixelValueSpec


def _generate_preview(image: PILImage | Path | bytes, pixel_values: PixelValueSpec | None = None) -> bytes:
    """Generate a 64x64 PNG thumbnail of an image.

    A value image, such as a `.npy`, a 16-bit PNG or a TIFF of floating-point numbers, is painted in
    gray first, on the default display range that its view declares, else on its automatic range: the
    minimum and a pixel that holds no value black, the maximum white (DATA-61, DATA-63). It is decoded
    by the type that its file gives, and the pixel values of its view apply only to a file of the
    declared type (DATA-64). An ordinary image is reduced as it is.

    Args:
        image: The image: a PIL image (not modified in-place), or its file or the bytes of its file.
        pixel_values: The pixel values of the image's view, None when it declares none or when no view
            is at hand.

    Returns:
        PNG-encoded thumbnail bytes.

    Raises:
        ValueError: The image is a value image that cannot be decoded.
    """
    # Imported here: pixano.datasets imports pixano.schemas when it loads.
    from pixano.datasets.value_ranges import gray_picture, gray_picture_of

    if isinstance(image, PILImage):
        picture = gray_picture_of(image, pixel_values)
        return _png_thumbnail(image if picture is None else picture)
    picture = gray_picture(image, pixel_values)
    if picture is not None:
        return _png_thumbnail(picture)
    with PIL.Image.open(io.BytesIO(image) if isinstance(image, bytes) else image) as pil_image:
        return _png_thumbnail(pil_image)


def _png_thumbnail(pil_image: PILImage) -> bytes:
    """Reduce a PIL image to a PNG of at most 64x64 pixels.

    Args:
        pil_image: Source PIL image (not modified in-place).

    Returns:
        PNG-encoded thumbnail bytes.
    """
    # draft() decodes JPEGs directly at reduced scale (~8x faster); it is a
    # no-op for other formats and must run before pixel access.
    pil_image.draft("RGB", (64, 64))
    thumb = pil_image.copy()
    thumb.thumbnail((64, 64))
    buf = io.BytesIO()
    thumb.save(buf, format="PNG")
    return buf.getvalue()


def _image_fields(source: Path | bytes) -> dict[str, Any]:
    """Read the size and the format of an image file, a `.npy` included, and its preview.

    The height of a `.npy` is its number of rows, its width its number of columns, and its format
    `NPY` (DATA-59). A value image, such as a `.npy`, a 16-bit PNG or a TIFF of floating-point numbers,
    takes its size from its header, and a preview painted in gray on its automatic range (DATA-61); a
    value image that nothing here decodes gets no preview. An ordinary image is read with Pillow.

    Args:
        source: The file, or its bytes.

    Returns:
        The fields of an `Image` that the file gives.

    Raises:
        ValueError: The file is a `.npy` that does not hold one real number per pixel (IO-142).
    """
    # Imported here: pixano.datasets imports pixano.schemas when it loads.
    from pixano.datasets.value_images import ImageFileError, is_npy, read_header

    try:
        header = read_header(source)
    except ImageFileError:
        if is_npy(source):
            raise
        header = None  # Pillow says why below
    if header is not None and header.is_value_image():
        fields: dict[str, Any] = {"width": header.width, "height": header.height, "format": header.format}
        try:
            fields.update(preview=_generate_preview(source), preview_format="png")
        except ImageFileError:
            pass
        return fields
    pil_image = PIL.Image.open(io.BytesIO(source) if isinstance(source, bytes) else source)
    return {
        "width": pil_image.width,
        "height": pil_image.height,
        "format": pil_image.format or "",
        "preview": _generate_preview(pil_image),
        "preview_format": "png",
    }


class Image(View):
    """Image record modality.

    Attributes:
        width: The image width.
        height: The image height.
        format: The image format.
    """

    width: int = 0
    height: int = 0
    format: str = ""

    def open(
        self,
        *,
        as_base64: bool = False,
    ) -> str | PILImage:
        """Open the image.

        Note:
            If `as_base64` is True, the image is returned as a base64 string formatted as
            "data:image/{image_format};base64,{base64}".

        Args:
            as_base64: Whether to return the opened image as a base64 data URI instead of a PIL image.

        Returns:
            The opened image as a `PIL.Image.Image`, or a base64 data URI string when `as_base64` is True.
        """
        if self.raw_bytes and len(self.raw_bytes) > 0:
            pil_image = PIL.Image.open(io.BytesIO(self.raw_bytes))

        elif self.uri:
            parsed = urlparse(self.uri)
            if parsed.scheme in ("http", "https"):
                data = urlopen(self.uri).read()  # noqa: S310
                pil_image = PIL.Image.open(io.BytesIO(data))
            elif parsed.scheme == "file":
                pil_image = PIL.Image.open(Path(parsed.path))
            else:
                pil_image = PIL.Image.open(Path(self.uri))
        else:
            raise ValueError("Image has no raw_bytes and no uri set.")

        if as_base64:
            return image_to_base64(pil_image)
        return pil_image

    @classmethod
    def from_uri(
        cls,
        record_id: str,
        logical_name: str,
        uri: str,
        *,
        id: str | None = None,
    ) -> Image:
        """Create an ``Image`` from a URI (local path or remote URL), a `.npy` included.

        Args:
            record_id: Record ID that owns this view.
            logical_name: Logical view name (e.g. ``"front_camera"``).
            uri: Absolute file path or remote ``http(s)`` URL.
            id: Optional explicit ID.  Auto-generated when `None`.

        Returns:
            A fully-populated ``Image`` instance.
        """
        if id is None:
            id = shortuuid.uuid()

        parsed = urlparse(uri)
        if parsed.scheme in ("http", "https"):
            source: Path | bytes = urlopen(uri).read()  # noqa: S310
        else:
            source = Path(uri)

        return cls(id=id, record_id=record_id, logical_name=logical_name, uri=uri, **_image_fields(source))

    @classmethod
    def from_bytes(
        cls,
        record_id: str,
        logical_name: str,
        raw_bytes: bytes,
        *,
        id: str | None = None,
    ) -> Image:
        """Create an ``Image`` from raw bytes, those of a `.npy` included.

        Args:
            record_id: Record ID that owns this view.
            logical_name: Logical view name (e.g. ``"front_camera"``).
            raw_bytes: Image file content as raw bytes.
            id: Optional explicit ID.  Auto-generated when `None`.

        Returns:
            A fully-populated ``Image`` instance.
        """
        if id is None:
            id = shortuuid.uuid()

        return cls(
            id=id, record_id=record_id, logical_name=logical_name, raw_bytes=raw_bytes, **_image_fields(raw_bytes)
        )

    @classmethod
    def from_pil(
        cls,
        record_id: str,
        logical_name: str,
        pil_image: PIL.Image,
        *,
        id: str | None = None,
    ) -> Image:
        """Create an ``Image`` from raw bytes.

        Args:
            record_id: Record ID that owns this view.
            logical_name: Logical view name (e.g. ``"front_camera"``).
            pil_image: PIL Image instance.
            id: Optional explicit ID.  Auto-generated when `None`.

        Returns:
            A fully-populated ``Image`` instance.
        """
        if id is None:
            id = shortuuid.uuid()

        width = pil_image.width
        height = pil_image.height
        fmt = pil_image.format or ""
        preview = _generate_preview(pil_image)

        # Get the raw bytes of the PIL image by saving it to a bytes buffer
        buffer = io.BytesIO()
        pil_image.save(buffer, format=fmt)
        raw_bytes = buffer.getvalue()

        return cls(
            id=id,
            record_id=record_id,
            logical_name=logical_name,
            raw_bytes=raw_bytes,
            width=width,
            height=height,
            format=fmt,
            preview=preview,
            preview_format="png",
        )


def is_image(cls: type, strict: bool = False) -> bool:
    """Check if the given class is ``Image`` or a subclass of ``Image``."""
    return issubclass_strict(cls, Image, strict)
