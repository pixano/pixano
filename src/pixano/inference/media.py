# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Media helpers for inference requests.

The pixano-inference `/v1` API accepts images (and video frames) as strings — a path, an
http(s) URL, or a base64 data-URI. When Pixano holds raw embedded bytes, they are encoded as a
``data:<mime>;base64,<...>`` URI here (with a small magic-number mime sniff).

A value image goes as the file that the dataset holds, a ``.npy`` included, named by its own type
(INF-36): `value_image_data_uri` tells one from an ordinary image, and `stored_bytes` reads the
file of a view that the app holds. `designate_view` gives what a task function of the SDK sends of
the image of a view.
"""

from __future__ import annotations

import base64
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlparse


if TYPE_CHECKING:
    # Not imported at run time: `import pixano.inference` loads nothing of `pixano.datasets`.
    from pixano.datasets.pixel_values import PixelValueSpec
    from pixano.schemas import Image


# The URIs that a task function of the SDK sends as they are: the app does not open them (IO-146), and a
# `pixano-inference` server reads only the http(s) ones (INF-33).
_REMOTE_PREFIXES = ("http://", "https://", "s3://")

# The first bytes of a TIFF: classic and BigTIFF, in either byte order.
_TIFF_SIGNATURES = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
# The first bytes of a `.npy` file, as `numpy.lib.format` writes them.
_NPY_MAGIC = b"\x93NUMPY"

#: The type of a `.npy` in a ``data:`` URI, which `pixano-inference` reads from 0.8.0.
NPY_MIME = "application/x-npy"


def detect_image_mime(data: bytes) -> str:
    """Infer an image MIME type from its leading magic bytes (defaults to PNG).

    A TIFF, classic or BigTIFF, is ``image/tiff``, and a ``.npy`` is ``application/x-npy`` (INF-36).
    """
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith(b"BM"):
        return "image/bmp"
    if data.startswith(_TIFF_SIGNATURES):
        return "image/tiff"
    if data.startswith(_NPY_MAGIC):
        return NPY_MIME
    return "image/png"


def bytes_to_data_uri(data: bytes) -> str:
    """Encode raw image bytes as a base64 ``data:`` URI with a sniffed MIME type."""
    mime = detect_image_mime(data)
    encoded = base64.b64encode(data).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def stored_bytes(raw_bytes: bytes, uri: str) -> bytes | None:
    """Read the file that a view holds, when the app can read it.

    The file is the one that `Image.open` reads: the bytes that the view embeds, else the file of
    its URI when that is a local path or a ``file://`` URI.

    Args:
        raw_bytes: The bytes that the view embeds, empty when it holds a URI.
        uri: The URI of the view, empty when it embeds its bytes.

    Returns:
        The bytes of the file; None for a remote URI, such as an ``http(s)://`` or an ``s3://`` one,
        which the app does not open (IO-146), and for a view that holds neither.

    Raises:
        OSError: The local file cannot be read.
    """
    if raw_bytes:
        return raw_bytes
    if not uri:
        return None
    parsed = urlparse(uri)
    if parsed.scheme == "file":
        return Path(parsed.path).read_bytes()
    if parsed.scheme:
        return None
    return Path(uri).read_bytes()


def value_image_data_uri(data: bytes | None, declared_dtype: str | None = None) -> str | None:
    """Give the ``data:`` URI of the file of a value image, which goes as the dataset holds it (INF-36).

    A value image needs no declaration (DATA-62): it is a ``.npy``, or a PNG or a TIFF of one channel of
    whole numbers of more than 8 bits or of floating-point numbers, or of 8 bits of the declared type
    (`ImageHeader.is_value_image`). A ``.npy`` whose header does not read is one too: the model server
    refuses it, and says why (INF-7).

    Args:
        data: The bytes of the file, None when the app does not hold them.
        declared_dtype: The type that the pixel values of the image's view declare, None when it
            declares none.

    Returns:
        The data URI of the bytes, named by their own type (`bytes_to_data_uri`). None for an ordinary
        image, for bytes whose header does not read and that are no ``.npy``, and for no bytes.
    """
    if not data:
        return None
    # Imported here, as `pixano.schemas.views.image` does: `import pixano.inference` loads nothing of
    # `pixano.datasets`, whose package loads the dataset engine.
    from pixano.datasets.value_images import ImageFileError, read_header

    try:
        is_value_image = read_header(data).is_value_image(declared_dtype)
    except ImageFileError:
        is_value_image = data.startswith(_NPY_MAGIC)
    return bytes_to_data_uri(data) if is_value_image else None


def designate_view(view: Image, pixel_values: PixelValueSpec | None = None) -> str:
    """Give what a task function of the SDK sends of the image of a view, or of a frame (INF-36).

    An image at an ``http(s)://`` or an ``s3://`` URI goes as that URI: the app does not open it (IO-146). A
    ``pixano-inference`` server reads by URL only ``http(s)``, from the hosts that its media policy admits (INF-33),
    and refuses an ``s3://`` one. A value image goes as the file that the dataset holds, a ``.npy`` included, named
    by its own type (`value_image_data_uri`). Any other image goes as Pillow writes it again
    (``view.open(as_base64=True)``), as it went before: a JPEG or an 8-bit PNG reaches the model as it did.

    Args:
        view: The image or the frame, as the dataset holds it: its bytes, or its URI.
        pixel_values: The pixel values that its view declares, None when it declares none. An 8-bit gray image is a
            value image only in a view that declares that type (DATA-62).

    Returns:
        The URI of the image, or its ``data:`` URI.

    Raises:
        OSError: The file of the image cannot be read, or Pillow does not open an image that is no value image.
        ValueError: The view holds neither bytes nor a URI.
    """
    if view.uri.startswith(_REMOTE_PREFIXES):
        return view.uri
    declared_dtype = pixel_values.dtype if pixel_values is not None else None
    data_uri = value_image_data_uri(stored_bytes(view.raw_bytes, view.uri), declared_dtype)
    return data_uri if data_uri is not None else view.open(as_base64=True)
