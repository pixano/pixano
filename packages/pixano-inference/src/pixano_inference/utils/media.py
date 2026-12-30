# =================================
# Copyright: CEA-LIST/DIASI/SIALV
# Author : pixano@cea.fr
# License: CECILL-C
# =================================

"""Image utilities.

A model reads an image with :func:`read_image`, the frames of a video with a :class:`VideoReader`,
and lists the frames of a folder given as a video with :func:`list_frames`. They read value images
(a ``.npy``, a PNG or a TIFF of numbers) as well as ordinary ones, which they read as
:func:`convert_string_to_image` does.
"""

from __future__ import annotations

import base64
import re
from collections import Counter
from collections.abc import Collection
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import IO, TYPE_CHECKING, Any, cast

import numpy as np

from pixano_inference.schemas.value_images import ImageRead, PixelValues

from .media_security import fetch_url_bytes, get_media_policy, is_http_url, resolve_local_path
from .value_images import (
    ValueImageHeader,
    _automatic_range,
    as_pixel_values,
    as_range,
    gray_levels,
    probe_value_image,
    read_numbers,
)


if TYPE_CHECKING:
    from PIL import Image


# A media subtype may contain digits and ".", "+", "-" (video/mp4, image/svg+xml, video/x-msvideo).
_MEDIA_SUBTYPE = r"[a-zA-Z0-9][a-zA-Z0-9.+-]*"
regex_media_base64 = rf"^(data:[a-zA-Z]+/{_MEDIA_SUBTYPE};base64,)"
# What `read_image` takes as a data: URI: any image, and the types a `.npy` comes as. It reads the
# kind of the medium from its bytes, whatever the type of the URI says.
_IMAGE_DATA_URI = re.compile(rf"^data:(image/{_MEDIA_SUBTYPE}|application/(x-npy|octet-stream));base64,")

#: The suffixes of the ordinary images that :func:`list_frames` takes as the frames of a folder.
FRAME_IMAGE_SUFFIXES: tuple[str, ...] = (".jpg", ".jpeg", ".png", ".bmp", ".webp")
#: The suffixes of the value images that :func:`list_frames` takes from a folder that holds no other.
FRAME_VALUE_SUFFIXES: tuple[str, ...] = (".npy", ".tif", ".tiff")


def match_base64_media(string: str, media: str | None = None) -> re.Match[str] | None:
    """Match a base64 media."""
    regex_media_base64 = rf"^(data:{media if media is not None else '[a-zA-Z]+'}/{_MEDIA_SUBTYPE};base64,)"
    return re.match(regex_media_base64, string)


def is_base64_media(string: str, media: str | None) -> bool:
    """Check if a string is a base64 media.

    The expected format is "data:{media}/{image_format};base64,{base64}".
    """
    return match_base64_media(string, media) is not None


def is_base64_image(string: str) -> bool:
    """Check if a string is a base64 image.

    The expected format is "data:image/{image_format};base64,{base64}".
    """
    return is_base64_media(string, "image")


def is_base64_video(string: str) -> bool:
    """Check if a string is a base64 video.

    The expected format is "data:video/{video_format};base64,{base64}".
    """
    return is_base64_media(string, "video")


def extract_media_from_base64(string: str) -> str:
    """Extract from a base64 media the actual base64 part."""
    match = match_base64_media(string)
    if match is None:
        raise ValueError("The string does not match the expected format.")
    return string[len(match.group(1)) :]


def _decode_image_under_policy(source: Any, policy: Any) -> Image.Image:
    """Open an image and enforce the format allowlist and pixel cap before decoding it.

    ``Image.open`` only reads the header, so both checks run before any pixel data is
    decoded. This is deliberately independent of Pillow's own ``MAX_IMAGE_PIXELS`` guard:
    several Pillow advisories are bypasses of that check in specific decoders, and the
    allowlist keeps request bytes away from the rarely-used decoders where most of its
    memory-safety bugs live. The byte caps elsewhere in the policy do not help here -- a
    few-KB file can decode to gigapixels.

    Args:
        source: Anything ``Image.open`` accepts (a path or a file-like object).
        policy: The active :class:`~.media_security.MediaPolicy`.

    Returns:
        The opened image, still undecoded.

    Raises:
        ValueError: If the format is not allowed or the image exceeds the pixel cap.
        ImportError: If Pillow is not installed (it comes with the ``server`` extra).
    """
    # Imported here: a base install has no Pillow, and this module must still import.
    try:
        from PIL import Image
    except ImportError as exc:
        raise ImportError(
            'Decoding an image requires Pillow. Install it with: pip install "pixano-inference[server]"'
        ) from exc

    image = Image.open(source)
    allowed: frozenset[str] = getattr(policy, "allowed_image_formats", frozenset())
    fmt = (image.format or "").upper()
    if allowed and fmt not in allowed:
        image.close()
        raise ValueError(
            f"Image format {fmt or 'unknown'!s} is not allowed. Allowed formats: {', '.join(sorted(allowed))}."
        )

    max_pixels = getattr(policy, "max_image_pixels", 0)
    if max_pixels:
        width, height = image.size
        if width * height > max_pixels:
            image.close()
            raise ValueError(
                f"Image is too large to decode: {width}x{height} = {width * height} pixels "
                f"exceeds the {max_pixels}-pixel limit."
            )
    return image


def convert_string_to_image(str_image: str | Path | bytes) -> Image.Image:
    """Convert a string, path, or bytes reference to an image, under the media policy.

    URLs are fetched with SSRF protection, timeouts, and a size cap; local paths are only
    accepted when they resolve under a configured media root (see
    :mod:`pixano_inference.utils.media_security`).

    Args:
        str_image: Image as a URL, base64 data-URI, local path, ``Path``, or raw bytes.

    Returns:
        The RGB image.

    Raises:
        ValueError: If the reference is invalid, the image format is not in the policy's
            allowlist, or the image exceeds the policy's pixel cap.
    """
    policy = get_media_policy()
    if isinstance(str_image, str):
        if is_http_url(str_image):
            image_bytes = fetch_url_bytes(str_image, max_bytes=policy.max_image_bytes, policy=policy)
            image_pil = _decode_image_under_policy(BytesIO(image_bytes), policy)
        elif is_base64_image(str_image):
            image_bytes = base64.b64decode(extract_media_from_base64(str_image))
            image_pil = _decode_image_under_policy(BytesIO(image_bytes), policy)
        else:
            image_pil = _decode_image_under_policy(resolve_local_path(str_image, policy), policy)
    elif isinstance(str_image, bytes):
        image_pil = _decode_image_under_policy(BytesIO(str_image), policy)
    elif isinstance(str_image, Path):
        image_pil = _decode_image_under_policy(resolve_local_path(str_image, policy), policy)
    else:
        raise ValueError("The image is not a valid path, URL or base64 string.")
    image_converted = image_pil.convert("RGB")
    return image_converted


@dataclass(frozen=True)
class ReadImage:
    """An image as the server read it for a model.

    Attributes:
        image: The RGB image that a model made for photos reads: an ordinary image as
            :func:`convert_string_to_image` reads it, a value image in gray on ``range``. ``None``
            for a value image read as numbers.
        numbers: The numbers of a value image as its file holds them: an array of its rows and its
            columns, of the type of the file. ``None`` for an ordinary image.
        pixel_values: The pixel values of the call, for a value image.
        range: The range of the gray image of a value image.
        read: What the answer says of the image: the range taken and the size read of a value image,
            nothing of an ordinary one. Put it in the ``media`` of the output.
    """

    image: Image.Image | None
    numbers: np.ndarray | None = None
    pixel_values: PixelValues | None = None
    range: tuple[int | float, int | float] | None = None
    read: ImageRead = field(default_factory=ImageRead)

    @property
    def is_value_image(self) -> bool:
        """Whether the image is a value image."""
        return self.numbers is not None


def read_image(
    image: str | Path | bytes,
    *,
    pixel_values: PixelValues | dict[str, Any] | None = None,
    range: Any = None,
    numbers: bool = False,
) -> ReadImage:
    """Read an image for a model, an ordinary image or a value image, under the media policy.

    A model calls it where it would call :func:`convert_string_to_image`, with the ``pixel_values``
    and the ``range`` that the call carries for the image. The server reads the type and the size of
    a value image from its file, whatever the call or the type of a ``data:`` URI says, and refuses
    one whose type is not the one that the pixel values declare. An ordinary image is read exactly as
    :func:`convert_string_to_image` reads it, whatever the call carries.

    Args:
        image: The image as a URL, a ``data:`` URI (``image/*``, ``application/x-npy`` or
            ``application/octet-stream``), a local path under a media root, or raw bytes.
        pixel_values: The pixel values that the view of the image declares, as a
            :class:`~pixano_inference.schemas.PixelValues` or as their JSON value.
        range: The range of the call, as two numbers, a whole number given as its digits included.
            Without it, a value image is read on its automatic range.
        numbers: ``True`` for a model made for numbers, which reads the numbers of a value image as
            its file holds them; ``False`` for a model made for photos, which reads it in gray: the
            minimum of the range and a pixel that holds no value black, the maximum white.

    Returns:
        The image as the model asked for it, and what the answer says of it (``read``).

    Raises:
        ValueError: If the reference or the image cannot be read under the media policy, or a value
            image holds another type than the pixel values declare.
    """
    return _read_image(image, as_pixel_values(pixel_values), as_range(range), numbers)[0]


def _read_image(
    image: str | Path | bytes,
    pixel_values: PixelValues | None,
    value_range: tuple[int | float, int | float] | None,
    numbers: bool,
) -> tuple[ReadImage, bool]:
    """Read an image, and tell whether its automatic range came from two different values."""
    policy = get_media_policy()
    source = _image_source(image, policy)
    stream: IO[bytes] = BytesIO(source) if isinstance(source, bytes) else source.open("rb")
    with stream:
        header = probe_value_image(stream, None if pixel_values is None else pixel_values.dtype)
        if header is not None:
            _check_value_image(header, pixel_values, policy)
            values = read_numbers(stream, header)
    if header is None:  # an ordinary image: the path of convert_string_to_image
        opened = BytesIO(source) if isinstance(source, bytes) else source
        return ReadImage(image=_decode_image_under_policy(opened, policy).convert("RGB")), False

    if numbers:
        size = ImageRead(width=header.width, height=header.height)
        return ReadImage(image=None, numbers=values, pixel_values=pixel_values, read=size), False
    distinct = False
    if value_range is None:
        value_range, distinct = _automatic_range(values, pixel_values)
    read = ImageRead(range=value_range, width=header.width, height=header.height)
    gray = _gray_image(gray_levels(values, value_range, pixel_values))
    return ReadImage(image=gray, numbers=values, pixel_values=pixel_values, range=value_range, read=read), distinct


def _image_source(image: Any, policy: Any) -> bytes | Path:
    """Resolve an image reference to its bytes or to its local path, as convert_string_to_image does."""
    if isinstance(image, str):
        if is_http_url(image):
            return fetch_url_bytes(image, max_bytes=policy.max_image_bytes, policy=policy)
        if _IMAGE_DATA_URI.match(image):
            return base64.b64decode(extract_media_from_base64(image))
        return resolve_local_path(image, policy)
    if isinstance(image, bytes):
        return image
    if isinstance(image, Path):
        return resolve_local_path(image, policy)
    raise ValueError("The image is not a valid path, URL or base64 string.")


def _check_value_image(header: ValueImageHeader, pixel_values: PixelValues | None, policy: Any) -> None:
    """Refuse a value image that the media policy or the pixel values of the call refuse, before decoding it.

    The pixel limit of the policy counts the pixels of the image, as its header gives them, and those of each tile of
    a compressed TIFF, which is decoded whole: nothing is allocated for a larger image. It is the only limit on the
    pixels of a value image, which Pillow's own decompression-bomb check never refuses. Each refusal says how to
    save the file, or what to declare, so that the server reads it.
    """
    allowed: frozenset[str] = getattr(policy, "allowed_image_formats", frozenset())
    if allowed and header.format not in allowed:
        raise ValueError(
            f"Image format {header.format} is not allowed. Allowed formats: {', '.join(sorted(allowed))}: save the "
            "image in one of them."
        )
    width, height = header.width, header.height
    if width == 0 or height == 0:
        raise ValueError(
            f"The {header.format} file holds no pixel: {width}x{height}: save it with one row and one column at least."
        )
    max_pixels = getattr(policy, "max_image_pixels", 0)
    if max_pixels and width * height > max_pixels:
        raise ValueError(
            f"Image is too large to decode: {width}x{height} = {width * height} pixels "
            f"exceeds the {max_pixels}-pixel limit: save it as smaller images."
        )
    if max_pixels and header.tile_pixels > max_pixels:
        raise ValueError(
            f"Image is too large to decode: its tiles of {header.tile_pixels} pixels each, each decoded whole, "
            f"exceed the {max_pixels}-pixel limit: save it in smaller tiles, or in strips."
        )
    if pixel_values is not None and header.dtype.name != pixel_values.dtype:
        raise ValueError(
            f"The image holds {header.dtype.name} numbers, and the pixel values of the call declare "
            f"{pixel_values.dtype}: the server does not read it with them. Save it as {pixel_values.dtype} numbers, "
            f"or declare {header.dtype.name}."
        )


def _gray_image(levels: np.ndarray) -> Image.Image:
    """The RGB image of gray levels, which a model made for photos reads as it reads a photo."""
    try:
        from PIL import Image
    except ImportError as exc:
        raise ImportError(
            'Decoding an image requires Pillow. Install it with: pip install "pixano-inference[server]"'
        ) from exc

    return Image.fromarray(levels).convert("RGB")


class VideoReader:
    """Read the frames of one video for a model, in order, each as :func:`read_image` reads an image.

    With a range, every frame of value images is read on it. Without one, the first frame that holds
    two different valid, finite values, and every frame after it, are read on the automatic range of
    that frame, and each frame before it on its own: a frame's range depends on no frame after it.
    Read the frames from the first frame of the call, so that the range is found from there.

    Attributes:
        media: What the answer says of each frame read, in order. Put it in the ``media`` of the output.
    """

    def __init__(
        self,
        *,
        pixel_values: PixelValues | dict[str, Any] | None = None,
        range: Any = None,
        numbers: bool = False,
    ) -> None:
        """Start a video with the pixel values and the range of the call.

        Args:
            pixel_values: The pixel values that the view of the video declares.
            range: The range of the call, if it carries one.
            numbers: ``True`` for a model made for numbers, as for :func:`read_image`.
        """
        self._pixel_values = as_pixel_values(pixel_values)
        self._range = as_range(range)
        self._numbers = numbers
        self.media: list[ImageRead] = []

    @property
    def range(self) -> tuple[int | float, int | float] | None:
        """The range of the video: the call's, else that of its first frame of two different values, if any yet.

        ``None`` for a video read as numbers, which takes no range. Put it in the ``range`` of the
        tracking output.
        """
        return None if self._numbers else self._range

    def read(self, frame: str | Path | bytes) -> ReadImage:
        """Read the next frame of the video.

        Args:
            frame: The frame, as :func:`read_image` takes an image.

        Returns:
            The frame as the model asked for it.
        """
        read, distinct = _read_image(frame, self._pixel_values, self._range, self._numbers)
        if distinct:
            self._range = read.range
        self.media.append(read.read)
        return read


def list_frames(
    folder: Path,
    *,
    image_suffixes: Collection[str] = FRAME_IMAGE_SUFFIXES,
    recursive: bool = False,
) -> list[Path]:
    """List the frames of a folder given as a video, sorted by path.

    A folder that holds ordinary images has those that the model reads (``image_suffixes``) as its
    frames, as before value images, and its ``.npy``, ``.tif`` and ``.tiff`` files are left out. A
    folder that holds none has its ``.npy``, ``.tif`` and ``.tiff`` files as its frames, and two of them
    of one name make the video unreadable.

    Args:
        folder: The folder, resolved under the media policy.
        image_suffixes: The suffixes of the ordinary images that the model reads as frames.
        recursive: Whether to take the frames of its subfolders too.

    Returns:
        The paths of the frames.

    Raises:
        ValueError: If a value image of the folder has a twin of the same name and another suffix.
    """
    files = [path for path in (folder.rglob("*") if recursive else folder.iterdir()) if path.is_file()]
    read = {suffix.lower() for suffix in image_suffixes} - set(FRAME_VALUE_SUFFIXES)
    if any(path.suffix.lower() in read | set(FRAME_IMAGE_SUFFIXES) for path in files):
        return sorted(path for path in files if path.suffix.lower() in read)
    frames = sorted(path for path in files if path.suffix.lower() in FRAME_VALUE_SUFFIXES)
    names = Counter((path.parent, path.stem) for path in frames)
    twins = sorted(str(parent / stem) for (parent, stem), count in names.items() if count > 1)
    if twins:
        raise ValueError(
            f"The folder holds two files for the frame(s) {', '.join(twins)}: "
            "keep one of a .npy, a .tif and a .tiff of each name."
        )
    return frames


def convert_string_video_to_bytes_or_path(
    str_video: list[str | Path | bytes] | str | Path | bytes,
) -> list[bytes | Path] | bytes | Path:
    """Convert a video reference to bytes or a path, under the media policy.

    URLs are fetched with SSRF protection, timeouts, and a size cap; local paths are only
    accepted when they resolve under a configured media root.

    Args:
        str_video: Video as a URL, base64 data-URI, local path, ``Path``, raw bytes, or a
            list of any of those (per-frame).

    Returns:
        The video as bytes or a resolved ``Path`` (or a list thereof).
    """
    policy = get_media_policy()
    if isinstance(str_video, list):
        return [
            cast(bytes | Path, convert_string_video_to_bytes_or_path(str_video_elem)) for str_video_elem in str_video
        ]
    if isinstance(str_video, bytes):
        return str_video
    if isinstance(str_video, str):
        if is_http_url(str_video):
            return fetch_url_bytes(str_video, max_bytes=policy.max_video_bytes, policy=policy)
        if is_base64_video(str_video):
            return base64.b64decode(extract_media_from_base64(str_video))
        return resolve_local_path(str_video, policy)
    elif isinstance(str_video, Path):
        return resolve_local_path(str_video, policy)
    else:
        raise ValueError("The video is not a valid path, URL or base64 string.")


def compress_rle(rle: dict[str, Any]) -> dict[str, Any | str]:
    """Compress an RLE encoded mask.

    Args:
        rle: RLE encoded mask as a dictionary.

    Returns:
        Compressed RLE encoded mask as a string.
    """
    counts = np.array(rle["counts"], dtype=np.uint32).tobytes()
    rle["counts"] = base64.b64encode(counts).decode("utf-8")
    return rle


def decode_rle_to_mask(rle: dict) -> np.ndarray:
    """Decode an RLE encoded mask.

    Args:
        rle: RLE encoded mask as a dictionary.

    Returns:
        Decoded binary mask of shape (height, width).
    """
    height, width = rle["size"]
    mask = np.empty(height * width, dtype=bool)
    idx = 0
    parity = False
    for count in rle["counts"]:
        mask[idx : idx + count] = parity
        idx += count
        parity = not parity
    mask = mask.reshape(width, height)
    return mask.transpose()  # Reshape to original shape


def decompress_rle(rle: dict[str, Any]) -> dict[str, Any]:
    """Decompress a compressed RLE encoded mask.

    Args:
        rle: Compressed RLE encoded mask as a string.

    Returns:
        Decompressed RLE encoded mask as a dictionary.
    """
    rle["counts"] = np.frombuffer(base64.b64decode(rle["counts"]), dtype=np.uint32).tolist()
    return rle
