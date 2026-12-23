# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The pictures that the adapters of external providers send of value images (INF-40, INF-41).

An external provider, OpenAI-compatible or Gemini, reads pictures, not arrays of numbers. When its adapter is given
the bytes of a value image (data-model.md), declared or not, it sends an 8-bit gray PNG of it instead, of the size of
its file, painted as a preview is (DATA-61) but on its effective range: the range of the call, else the
``default_display_range`` of its pixel values, else its automatic range (DATA-60, DATA-63). The minimum and a pixel
that holds no value are black, the maximum white. The painter of the small pictures paints it
(`pixano.datasets.value_ranges`): an adapter and a preview take the same automatic range, and compare every number
exactly (DATA-66).

- `provider_picture` gives what an adapter sends of one image.
- `provider_images` gives it for each image of a call, with the pixel values and the range of each.
- `provider_messages` gives the messages of a prompt as an external provider gets them: the image of a content part
  given as a ``data:`` URI is painted on the pixel values and the range that the part carries, and both keys, which
  an external provider does not know, are taken off every image part.

An image named by a URL passes as it is: the app does not fetch it (INF-40, IO-146). So does an ordinary image, such
as a JPEG or an 8-bit PNG, and so do bytes that are no image that Pixano reads: they reach the provider as they did
before. A value image whose file holds another type than its pixel values declare is refused (INF-41), and so is one
that cannot be decoded: `InferenceRequestError` 422 ``invalid_media``, before anything is sent. Pixel values or a
range that cannot be valid are refused with 422 ``invalid_request``, as the wire of `pixano-inference` refuses them.
"""

from __future__ import annotations

import base64
import binascii
import io
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote_to_bytes

from pixano_inference.schemas import PixelValues, ValueRange
from pixano_inference.schemas.value_images import check_aligned
from pydantic import TypeAdapter, ValidationError

from ..exceptions import InferenceRequestError
from ..wire_values import call_range


if TYPE_CHECKING:
    import numpy as np

    # Not imported at run time: `import pixano.inference` loads nothing of `pixano.datasets`.
    from pixano.datasets.pixel_values import PixelValueSpec

    from ..types import VLMInput

    # A range as Pixano's types hold it: two exact numbers, the first below the second.
    _Range = tuple[int | float, int | float]


#: The keys that the content part of an image of a prompt carries beside its ``image_url``, for a model server
#: that reads value images (INF-38). An external provider does not know them.
VALUE_IMAGE_KEYS = ("pixel_values", "range")

# A URL that names a place to fetch an image from, such as ``https://`` or ``s3://``: the app does not fetch it.
_URL = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://")

# The wire's range: two finite numbers, the first below the second, a whole number given as its digits read as an
# ``int``.
_RANGE: TypeAdapter[Any] = TypeAdapter(ValueRange)


def provider_picture(
    image: str | Path,
    pixel_values: PixelValueSpec | None = None,
    value_range: _Range | None = None,
    *,
    name: str = "the image",
) -> str | Path:
    """Give what the adapter of an external provider sends of an image (INF-40, INF-41).

    The adapter reads the bytes of an image given as a ``data:`` URI, as the path of a local file or as base64. It
    tells a value image from an ordinary one by its file, whatever the call says of its type: a ``.npy``, or a PNG or
    a TIFF of one channel of whole numbers of more than 8 bits or of floating-point numbers, or of 8 bits in a view
    that declares that type (DATA-62). It decodes a value image by the type and the size of its file (DATA-64).

    Args:
        image: The image as the call gives it: a URL, a ``data:`` URI, the path of a local file, or its bytes in
            base64.
        pixel_values: The pixel values that the view of the image declares, None when it declares none.
        value_range: The range of the call for the image, None when it gives none.
        name: What names the image in a refusal, such as ``images[0]``.

    Returns:
        For a value image, the ``data:`` URI of an 8-bit gray PNG of it, of the size of its file, painted on its
        effective range. For any other image, `image` as it is given.

    Raises:
        InferenceRequestError: 422 ``invalid_media`` for a value image whose file holds another type than
            `pixel_values` declare, or that cannot be decoded, a ``.npy`` whose header does not read included;
            422 ``invalid_request`` for a range that cannot be valid.
    """
    value_range = _value_range(value_range, "range")
    source = _given_bytes(image)
    if source is None:
        return image
    picture = _gray_picture(source, pixel_values, value_range, name)
    return image if picture is None else picture


def provider_images(input_data: VLMInput) -> list[str | Path] | None:
    """Give the images of a call as the adapter of an external provider sends them (INF-40, INF-41).

    Each image goes with the pixel values and the range of its own view, from lists aligned with the images, as the
    wire has them: one per image, None for an image that has none (`check_aligned`).

    Args:
        input_data: The call.

    Returns:
        The images of the call, each as `provider_picture` gives it, in order; the call's own None or empty list
        when it has no image.

    Raises:
        InferenceRequestError: 422 ``invalid_request`` for pixel values or ranges that do not go with the images, or
            that cannot be valid, checked before any image is read; 422 ``invalid_media`` for an image that
            `provider_picture` refuses.
    """
    images = input_data.images
    _check_aligned(images, "pixel_values", input_data.pixel_values)
    _check_aligned(images, "range", input_data.range)
    if not images:
        return images
    unset: list[Any] = [None] * len(images)
    given = zip(input_data.pixel_values or unset, input_data.range or unset)
    checked = [
        (_pixel_values(spec, f"pixel_values[{index}]"), _value_range(value_range, f"range[{index}]"))
        for index, (spec, value_range) in enumerate(given)
    ]
    return [
        provider_picture(image, spec, value_range, name=f"images[{index}]")
        for index, (image, (spec, value_range)) in enumerate(zip(images, checked))
    ]


def provider_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Give the messages of a prompt as the adapter of an external provider sends them (INF-40, INF-41).

    The image of a content part given as a ``data:`` URI is painted as `provider_picture` paints an image of the
    call, on the ``pixel_values`` and the ``range`` that the part carries beside its ``image_url`` (INF-38), else as
    an image whose view declares none. An image named otherwise, by a URL for one, passes as it is: the app reads no
    file that a prompt names. Both keys are taken off every image part, which an external provider does not know.

    Args:
        messages: The messages of the prompt, in the shape of the OpenAI-compatible API.

    Returns:
        Copies of the messages and of their content parts: the prompt of the call stays as it is.

    Raises:
        InferenceRequestError: 422 ``invalid_request`` for pixel values or a range of a part that cannot be valid;
            422 ``invalid_media`` for an image that `provider_picture` refuses.
    """
    sent: list[dict[str, Any]] = []
    for index, message in enumerate(messages):
        content = message.get("content")
        if not isinstance(content, list):
            sent.append(dict(message))
            continue
        parts = [_provider_part(part, f"prompt[{index}].content[{position}]") for position, part in enumerate(content)]
        sent.append({**message, "content": parts})
    return sent


def _provider_part(part: Any, where: str) -> Any:
    """A copy of a content part of a prompt, its image as the provider gets it, without the keys it does not know."""
    if not isinstance(part, dict):
        return part
    if part.get("type") != "image_url":
        return dict(part)
    pixel_values = _pixel_values(part.get("pixel_values"), f"{where}.pixel_values")
    value_range = _value_range(part.get("range"), f"{where}.range")
    sent = {key: value for key, value in part.items() if key not in VALUE_IMAGE_KEYS}
    image_url = part.get("image_url")
    if not isinstance(image_url, dict):
        return sent
    url = image_url.get("url")
    if isinstance(url, str) and url.startswith("data:"):
        picture = provider_picture(url, pixel_values, value_range, name=where)
        if picture != url:
            sent["image_url"] = {**image_url, "url": picture}
    return sent


def _given_bytes(image: str | Path) -> bytes | Path | None:
    """The bytes, or the local file, that the adapter is given of an image; None for an image that it does not read.

    A ``data:`` URI gives its bytes, the path of a local file that file, and any other text the bytes that it
    writes in base64, if it writes any. A URL gives none: the app does not fetch it.
    """
    if isinstance(image, Path):
        return image if _is_file(image) else None
    if not isinstance(image, str):
        return None
    if image.startswith("data:"):
        return _data_uri_bytes(image)
    if _URL.match(image):
        return None
    if _is_file(Path(image)):
        return Path(image)
    return _base64_bytes(image)


def _is_file(path: Path) -> bool:
    """Whether a path names a local file; False for a text that no path can be, such as one too long for a name."""
    try:
        return path.is_file()
    except (OSError, ValueError):
        return False


def _data_uri_bytes(uri: str) -> bytes | None:
    """The bytes of a ``data:`` URI (RFC 2397), in base64 or not; None for one that writes none.

    Its data is percent-decoded first, as RFC 2397 has it and as Python's `urllib` reads it: base64 holds no ``%``.
    """
    header, comma, data = uri.partition(",")
    if not comma:
        return None
    written = unquote_to_bytes(data)
    if header.lower().endswith(";base64"):
        return _base64_bytes(written)
    return written


def _base64_bytes(text: str | bytes) -> bytes | None:
    """The bytes that a text writes in base64, cut in lines or not; None for a text that is not base64."""
    joined = b"".join(text.split()) if isinstance(text, bytes) else "".join(text.split())
    try:
        return base64.b64decode(joined, validate=True)
    except (binascii.Error, ValueError):
        return None


def _gray_picture(
    source: bytes | Path, pixel_values: PixelValueSpec | None, value_range: _Range | None, name: str
) -> str | None:
    """The ``data:`` URI of the gray picture of a value image; None for any other image (`provider_picture`)."""
    # Imported here, as `pixano.schemas.views.image` does: `import pixano.inference` loads nothing of
    # `pixano.datasets`, whose package loads the dataset engine.
    from pixano.datasets.value_images import ImageFileError, decode, read_header
    from pixano.datasets.value_ranges import effective_range, holds_value, paint_gray

    declared = pixel_values.dtype if pixel_values is not None else None
    try:
        header = read_header(source, name)
    except ImageFileError as error:
        if not _holds_npy(source):
            return None  # no image that Pixano reads: the provider gets it as the call gives it
        # A `.npy` is a value image, declared or not, and one whose header does not read cannot be decoded.
        raise _refused(str(error)) from None
    if not header.is_value_image(declared):
        return None
    if declared is not None and header.dtype_name != declared:
        # Its range, its invalid values and its conversion are written for the declared type (INF-41). The refusal
        # names both types, as the app does (UI-108).
        held = header.dtype_name
        raise _refused(
            f"'{name}' holds {held} numbers, and its pixel values declare {declared}: it is not sent with them. "
            f"Save it as {declared} numbers, or declare {held}."
        )
    try:
        pixels = decode(source, name)
    except ImageFileError as error:
        raise _refused(str(error)) from None
    chosen = call_range(value_range, pixel_values)
    effective = chosen if chosen is not None else effective_range(pixels, pixel_values)
    return _png_data_uri(paint_gray(pixels, effective, holds_value(pixels, pixel_values)))


def _holds_npy(source: bytes | Path) -> bool:
    """Whether a file is a `.npy`, by its first bytes; False for a file that cannot be read."""
    from pixano.datasets.value_images import is_npy

    try:
        return is_npy(source)
    except OSError:
        return False


def _png_data_uri(gray: np.ndarray) -> str:
    """The ``data:`` URI of the 8-bit gray PNG (mode ``L``) of gray levels, lossless: the levels reach the provider."""
    import PIL.Image

    buffer = io.BytesIO()
    PIL.Image.fromarray(gray).save(buffer, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


def _check_aligned(images: Any, name: str, values: Any) -> None:
    """Refuse a per-image field that does not go with the images of the call, as the wire refuses it (INF-30)."""
    try:
        check_aligned(images, name, values)
    except ValueError as error:
        raise InferenceRequestError(status_code=422, code="invalid_request", message=str(error)) from None


def _pixel_values(value: Any, where: str) -> PixelValueSpec | None:
    """Read pixel values as the wire reads them, in their JSON form or as Pixano's own; None for none.

    The content part of an image of a prompt carries them in their JSON form, which the wire reads in either
    spelling of its fields, ``default_display_range`` or ``defaultDisplayRange``.
    """
    if value is None:
        return None
    from pixano.datasets.pixel_values import PixelValueSpec

    if isinstance(value, PixelValueSpec):
        return value
    try:
        wire = PixelValues.model_validate(value)
        # Its JSON writes a whole number beyond ±(2⁵³ − 1) as its digits, which read back as the same `int`.
        return PixelValueSpec.model_validate(wire.model_dump(mode="json"))
    except ValidationError as error:
        raise _invalid_request(where, error) from None


def _value_range(value: Any, where: str) -> _Range | None:
    """Read a range as the wire reads it, a whole number given as its digits read as an ``int``; None for none."""
    if value is None:
        return None
    try:
        return _RANGE.validate_python(value)
    except ValidationError as error:
        raise _invalid_request(where, error) from None


def _invalid_request(where: str, error: ValidationError) -> InferenceRequestError:
    """The 422 for a value of the call that cannot be valid, each of its errors on one line (INF-30)."""
    details = "; ".join(
        f"{'.'.join(str(item) for item in (where, *detail['loc']))}: {detail['msg']}" for detail in error.errors()
    )
    return InferenceRequestError(status_code=422, code="invalid_request", message=details)


def _refused(message: str) -> InferenceRequestError:
    """The 422 for a value image that the adapter does not send (INF-41)."""
    return InferenceRequestError(status_code=422, code="invalid_media", message=message)
