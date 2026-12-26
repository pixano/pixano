# =================================
# Copyright: CEA-LIST/DIASI/SIALV
# Author : pixano@cea.fr
# License: CECILL-C
# =================================

"""The numbers of a value image: their type and size, their automatic range and their gray image.

A value image holds numbers to read, not colors to show: a ``.npy`` array, or a PNG or a TIFF of one
channel whose numbers are whole numbers of more than 8 bits or floating-point numbers. A gray PNG or
TIFF of 8 bits is one too when the call declares that type. Any other image is an ordinary image.

The type and the size come from the file, never from the call or from the type of a ``data:`` URI:
the ``.npy`` header, the PNG ``IHDR`` chunk, the TIFF tags. A ``.npy`` is read without pickles. A TIFF
is decoded by Pillow for the types that it decodes right, and from its uncompressed strips or tiles
for the others.

Everything here works on numpy alone, Pillow being imported only to decode a PNG or a TIFF.
"""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass, field
from fractions import Fraction
from typing import IO, Any, Iterator

import numpy as np
from pydantic import TypeAdapter

from pixano_inference.schemas.value_images import PIXEL_DTYPES, PixelValues, ValueRange


NPY = "NPY"
PNG = "PNG"
TIFF = "TIFF"

_NPY_MAGIC = b"\x93NUMPY"
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_TIFF_MAGICS = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")

# The TIFF tags that give the type, the size and the layout of an image.
_WIDTH, _LENGTH, _BITS, _COMPRESSION, _PHOTOMETRIC, _FILL_ORDER = 256, 257, 258, 259, 262, 266
_STRIP_OFFSETS, _SAMPLES, _ROWS_PER_STRIP = 273, 277, 278
_TILE_WIDTH, _TILE_LENGTH, _TILE_OFFSETS, _SAMPLE_FORMAT = 322, 323, 324, 339
_TIFF_TAGS = frozenset(
    {
        _WIDTH,
        _LENGTH,
        _BITS,
        _COMPRESSION,
        _PHOTOMETRIC,
        _FILL_ORDER,
        _STRIP_OFFSETS,
        _SAMPLES,
        _ROWS_PER_STRIP,
        _TILE_WIDTH,
        _TILE_LENGTH,
        _TILE_OFFSETS,
        _SAMPLE_FORMAT,
    }
)
# The integer types of the TIFF fields: BYTE, SHORT, LONG, SBYTE, SSHORT, SLONG, LONG8, SLONG8, IFD8.
_TIFF_FIELD_TYPES = {1: "u1", 3: "u2", 4: "u4", 6: "i1", 8: "i2", 9: "i4", 13: "u4", 16: "u8", 17: "i8", 18: "u8"}
_TIFF_MAX_ENTRIES = 4096
_TIFF_SAMPLE_KINDS = {1: "u", 2: "i", 3: "f"}
# The types whose one-channel, black-is-zero TIFF Pillow 12 decodes to the numbers of the file. It
# reads a signed 8-bit TIFF as unsigned and an unsigned 32-bit one as signed, and opens no 64-bit or
# 16-bit floating-point one (``OPEN_INFO``, ``PIL/TiffImagePlugin.py``).
_PILLOW_TIFF_TYPES = frozenset({"uint8", "uint16", "int16", "int32", "float32"})
# The types of a compressed TIFF that Pillow 12 gives back with the bytes of each number swapped when
# the file holds them in the other byte order than the machine's: libtiff decodes them to the order of
# the machine, and Pillow tells its raw mode so only for 16-bit unsigned numbers (``_setup``,
# ``PIL/TiffImagePlugin.py``). Such a TIFF goes to the reader of uncompressed strips and tiles, which
# refuses it: its bytes are never swapped back, which would swap them twice once Pillow is fixed.
_PILLOW_SWAPS_COMPRESSED = frozenset({"int16", "int32", "float32"})

# The pixels that ``gray_levels`` paints, and ``holds_no_value`` compares, at a time, so that what they
# compute on the way, up to 8 bytes a pixel, stays the size of one chunk and not of the image.
_GRAY_CHUNK = 1 << 20

_RANGE: TypeAdapter[Any] = TypeAdapter(ValueRange)


def _no_offsets() -> np.ndarray:
    return np.zeros(0, dtype=np.int64)


@dataclass(frozen=True)
class TiffLayout:
    """Where the numbers of a TIFF are, and how they are stored."""

    big_endian: bool
    big: bool
    compression: int
    photometric: int | None
    fill_order: int
    rows_per_strip: int
    strip_offsets: np.ndarray = field(default_factory=_no_offsets)
    tile_width: int = 0
    tile_length: int = 0
    tile_offsets: np.ndarray = field(default_factory=_no_offsets)


@dataclass(frozen=True)
class ValueImageHeader:
    """The type and the size of a value image, as its file gives them.

    Attributes:
        format: ``NPY``, ``PNG`` or ``TIFF``: the name under which the media policy allows the format.
        dtype: The type of the numbers, with the byte order of the file.
        width: The number of columns.
        height: The number of rows.
        tiff: Where the numbers of a TIFF are.
    """

    format: str
    dtype: np.dtype
    width: int
    height: int
    tiff: TiffLayout | None = field(default=None, repr=False)


def as_pixel_values(pixel_values: PixelValues | Any | None) -> PixelValues | None:
    """Read pixel values given as a :class:`PixelValues` or as their JSON value."""
    if pixel_values is None or isinstance(pixel_values, PixelValues):
        return pixel_values
    return PixelValues.model_validate(pixel_values)


def as_range(value_range: Any) -> tuple[int | float, int | float] | None:
    """Read a range given as two numbers, a whole number given as its digits included."""
    if value_range is None:
        return None
    return _RANGE.validate_python(value_range)


# --- The type and the size, from the file --------------------------------------------------------


def probe_value_image(stream: IO[bytes], declared: str | None = None) -> ValueImageHeader | None:
    """Read the type and the size of a value image from its header, or tell an ordinary image.

    A ``.npy`` is a value image whatever its type. A PNG or a TIFF is one when it holds one channel of
    whole numbers of more than 8 bits or of floating-point numbers, or of 8-bit numbers of the
    declared type. A PNG or a TIFF whose header this does not understand is left to Pillow, as an
    ordinary image.

    Args:
        stream: The file, seekable. It is read from its start, and left at its start.
        declared: The type that the pixel values of the call declare, if any.

    Returns:
        The header of a value image, ``None`` for an ordinary image.

    Raises:
        ValueError: For a ``.npy`` that is not a value image: a damaged header, an array of Python
            objects, of other numbers than integers or floating-point numbers of 8 to 64 bits, or of
            more than one number per pixel.
    """
    stream.seek(0)
    head = stream.read(32)
    stream.seek(0)
    header: ValueImageHeader | None
    if head.startswith(_NPY_MAGIC):
        header = _probe_npy(stream)
        stream.seek(0)
        return header
    if head.startswith(_PNG_SIGNATURE):
        header = _probe_png(head)
    elif head[:4] in _TIFF_MAGICS:
        header = _probe_tiff(stream)
        stream.seek(0)
    else:
        return None
    if header is not None and header.dtype.itemsize == 1 and header.dtype.name != declared:
        return None  # a gray 8-bit image is a value image only when the call declares its type
    return header


def _probe_npy(stream: IO[bytes]) -> ValueImageHeader:
    fmt = np.lib.format
    try:
        version = fmt.read_magic(stream)
        if version == (1, 0):
            shape, _, dtype = fmt.read_array_header_1_0(stream)
        else:
            shape, _, dtype = fmt.read_array_header_2_0(stream)
    except (ValueError, OSError, SyntaxError) as exc:
        raise ValueError(f"The server cannot read this .npy file: {exc}") from exc
    if dtype.hasobject:
        raise ValueError("The .npy file holds Python objects, which the server does not load.")
    if dtype.kind not in "iuf" or dtype.name not in PIXEL_DTYPES:
        raise ValueError(
            f"The .npy file holds {dtype} numbers. A value image holds integers or floating-point numbers "
            f"of 8 to 64 bits: {', '.join(PIXEL_DTYPES)}."
        )
    rows, columns = _rows_and_columns(tuple(shape))
    return ValueImageHeader(NPY, dtype, width=columns, height=rows)


def _rows_and_columns(shape: tuple[int, ...]) -> tuple[int, int]:
    """The rows and the columns of an array of one number per pixel, as IO-142 counts them.

    An axis of length 1 does not count, and the rows come before the columns. When a single axis is
    longer than 1, it holds the columns if it is the last axis, and the rows otherwise: (1, 640) is
    one row, (480, 1) and (480, 1, 1) one column, (1, 640, 1) 640 rows of one column. An array of no
    axis longer than 1 is one pixel. This is the rule of Pixano's import, so that the server reads
    the size that the dataset records.
    """
    if 0 in shape:
        raise ValueError(f"The .npy file holds an array of shape {shape}, with no pixel.")
    long_axes = [position for position, length in enumerate(shape) if length != 1]
    if len(shape) < 2 or len(long_axes) > 2:
        raise ValueError(
            f"The .npy file holds an array of shape {shape}. A value image holds one number per pixel, in "
            "rows and columns: an array of at least two axes, at most two of them longer than 1, such as "
            "(rows, columns), (rows, columns, 1) or (1, rows, columns)."
        )
    if len(long_axes) == 2:
        return shape[long_axes[0]], shape[long_axes[1]]
    if not long_axes:
        return 1, 1
    position = long_axes[0]
    return (1, shape[position]) if position == len(shape) - 1 else (shape[position], 1)


def _probe_png(head: bytes) -> ValueImageHeader | None:
    if len(head) < 26 or head[12:16] != b"IHDR":
        return None
    width, height = struct.unpack(">II", head[16:24])
    depth, color_type = head[24], head[25]
    if color_type != 0 or depth not in (8, 16):  # one gray channel of 8 or 16 bits
        return None
    return ValueImageHeader(PNG, np.dtype(">u2" if depth == 16 else "u1"), width=width, height=height)


def _probe_tiff(stream: IO[bytes]) -> ValueImageHeader | None:
    parsed = _read_tiff_tags(stream)
    if parsed is None:
        return None
    order, big, tags = parsed

    def first(tag: int, default: int | None = None) -> int | None:
        values = tags.get(tag)
        return int(values[0]) if values is not None and len(values) else default

    bits = tags.get(_BITS, np.ones(1, dtype=np.int64))
    kind = _TIFF_SAMPLE_KINDS.get(first(_SAMPLE_FORMAT, 1) or 1)
    photometric = first(_PHOTOMETRIC)
    width, height = first(_WIDTH), first(_LENGTH)
    if first(_SAMPLES, 1) != 1 or len(bits) != 1 or kind is None or photometric not in (None, 0, 1):
        return None
    if width is None or height is None or bits[0] not in (8, 16, 32, 64) or (kind == "f" and bits[0] == 8):
        return None
    layout = TiffLayout(
        big_endian=order == ">",
        big=big,
        compression=first(_COMPRESSION, 1) or 1,
        photometric=photometric,
        fill_order=first(_FILL_ORDER, 1) or 1,
        rows_per_strip=min(first(_ROWS_PER_STRIP, height) or height, height),
        strip_offsets=tags.get(_STRIP_OFFSETS, _no_offsets()),
        tile_width=first(_TILE_WIDTH, 0) or 0,
        tile_length=first(_TILE_LENGTH, 0) or 0,
        tile_offsets=tags.get(_TILE_OFFSETS, _no_offsets()),
    )
    dtype = np.dtype(f"{order}{kind}{bits[0] // 8}")
    return ValueImageHeader(TIFF, dtype, width=width, height=height, tiff=layout)


def _read_tiff_tags(stream: IO[bytes]) -> tuple[str, bool, dict[int, np.ndarray]] | None:
    """Read the byte order, the kind (BigTIFF or not) and the tags of the first image of a TIFF, or ``None``."""
    stream.seek(0, 2)
    size = stream.tell()
    stream.seek(0)
    head = stream.read(16)
    order = {b"II": "<", b"MM": ">"}.get(head[:2])
    if order is None or len(head) < 8:
        return None
    (magic,) = struct.unpack(order + "H", head[2:4])
    if magic == 42:
        (offset,) = struct.unpack(order + "I", head[4:8])
        count_format, entry_format, pointer_format, inline = "H", "HHI4s", "I", 4
    elif magic == 43 and len(head) == 16 and struct.unpack(order + "HH", head[4:8]) == (8, 0):
        (offset,) = struct.unpack(order + "Q", head[8:16])
        count_format, entry_format, pointer_format, inline = "Q", "HHQ8s", "Q", 8
    else:
        return None
    count_size, entry_size = struct.calcsize(count_format), struct.calcsize(order + entry_format)
    if offset + count_size > size:
        return None
    stream.seek(offset)
    (count,) = struct.unpack(order + count_format, stream.read(count_size))
    if count > _TIFF_MAX_ENTRIES or offset + count_size + count * entry_size > size:
        return None
    entries = stream.read(count * entry_size)
    tags: dict[int, np.ndarray] = {}
    for index in range(count):
        tag, field_type, number, value = struct.unpack_from(order + entry_format, entries, index * entry_size)
        field_dtype = _TIFF_FIELD_TYPES.get(field_type)
        if tag not in _TIFF_TAGS or field_dtype is None:
            continue
        nbytes = number * int(field_dtype[1])
        if nbytes <= inline:
            data = value[:nbytes]
        else:
            (pointer,) = struct.unpack(order + pointer_format, value)
            if pointer + nbytes > size:
                return None
            stream.seek(pointer)
            data = stream.read(nbytes)
        tags[tag] = np.frombuffer(data, dtype=order + field_dtype).astype(np.int64)
    return order, magic == 43, tags


# --- The numbers --------------------------------------------------------------------------------


def read_numbers(stream: IO[bytes], header: ValueImageHeader) -> np.ndarray:
    """Decode the numbers of a value image, as its file holds them.

    Args:
        stream: The file, seekable.
        header: Its header, from :func:`probe_value_image`.

    Returns:
        An array of its rows and its columns, of the type of the file in the byte order of the machine.

    Raises:
        ValueError: If the file cannot be decoded, such as a compressed TIFF of a type that Pillow
            does not decode right.
    """
    stream.seek(0)
    if header.format == NPY:
        try:
            numbers = np.lib.format.read_array(stream, allow_pickle=False)
        except (ValueError, OSError, EOFError) as exc:
            raise ValueError(f"The server cannot read this .npy file: {exc}") from exc
    elif header.format == PNG or (header.format == TIFF and _pillow_reads(header)):
        numbers = _read_with_pillow(stream, header)
    else:
        numbers = _read_tiff(stream, header)
    numbers = numbers.reshape(header.height, header.width)
    return numbers.astype(numbers.dtype.newbyteorder("="), copy=False)


def _pillow_reads(header: ValueImageHeader) -> bool:
    """Whether Pillow decodes the numbers of a TIFF right.

    It misreads a big-endian BigTIFF as a classic one, and swaps the bytes of the numbers of a
    compressed TIFF that holds them in the other byte order than the machine's
    (``_PILLOW_SWAPS_COMPRESSED``).
    """
    layout = header.tiff
    swapped = layout is not None and layout.compression != 1 and not header.dtype.isnative
    return (
        layout is not None
        and layout.photometric == 1
        and layout.fill_order == 1
        and header.dtype.name in _PILLOW_TIFF_TYPES
        and not (layout.big and layout.big_endian)
        and not (swapped and header.dtype.name in _PILLOW_SWAPS_COMPRESSED)
    )


def _read_with_pillow(stream: IO[bytes], header: ValueImageHeader) -> np.ndarray:
    try:
        from PIL import Image
    except ImportError as exc:
        raise ImportError(
            'Decoding an image requires Pillow. Install it with: pip install "pixano-inference[server]"'
        ) from exc

    with Image.open(stream) as image:
        if image.format != header.format or image.size != (header.width, header.height):
            raise ValueError(f"The server cannot read this {header.format} file as one channel of numbers.")
        numbers = np.asarray(image)
    if numbers.shape != (header.height, header.width):
        raise ValueError(f"The server cannot read this {header.format} file as one channel of numbers.")
    return numbers.astype(header.dtype.newbyteorder("="))


def _read_tiff(stream: IO[bytes], header: ValueImageHeader) -> np.ndarray:
    """Decode the uncompressed strips or tiles of a one-channel TIFF."""
    layout = header.tiff
    assert layout is not None
    if layout.compression != 1:
        raise ValueError(
            f"The server reads this TIFF of {header.dtype.name} numbers only uncompressed, "
            f"and it is compressed (compression {layout.compression})."
        )
    if layout.fill_order != 1:
        raise ValueError(
            f"The server cannot read this TIFF: it stores the bits of each byte in reverse order "
            f"(fill order {layout.fill_order})."
        )
    width, height, dtype = header.width, header.height, header.dtype
    stream.seek(0, 2)
    size = stream.tell()
    numbers = np.empty((height, width), dtype=dtype)
    if layout.tile_width and layout.tile_length:
        across = -(-width // layout.tile_width)
        down = -(-height // layout.tile_length)
        if len(layout.tile_offsets) < across * down:
            raise ValueError("The TIFF file lacks tiles.")
        tile_size = layout.tile_width * layout.tile_length
        for index in range(across * down):
            tile = _read_block(stream, size, int(layout.tile_offsets[index]), tile_size, dtype)
            tile = tile.reshape(layout.tile_length, layout.tile_width)
            top, left = (index // across) * layout.tile_length, (index % across) * layout.tile_width
            rows, columns = min(layout.tile_length, height - top), min(layout.tile_width, width - left)
            numbers[top : top + rows, left : left + columns] = tile[:rows, :columns]
        return numbers
    row = 0
    for offset in layout.strip_offsets:
        rows = min(layout.rows_per_strip, height - row)
        numbers[row : row + rows] = _read_block(stream, size, int(offset), rows * width, dtype).reshape(rows, width)
        row += rows
        if row == height:
            return numbers
    raise ValueError("The TIFF file lacks strips.")


def _read_block(stream: IO[bytes], size: int, offset: int, count: int, dtype: np.dtype) -> np.ndarray:
    """Read ``count`` numbers at ``offset``, which must lie inside the ``size`` bytes of the file."""
    nbytes = count * dtype.itemsize
    if offset + nbytes > size:
        raise ValueError("The TIFF file is truncated.")
    stream.seek(offset)
    return np.frombuffer(stream.read(nbytes), dtype=dtype)


# --- The pixels that hold no value, the automatic range, the gray image -------------------------


def holds_no_value(numbers: np.ndarray, pixel_values: PixelValues | None = None) -> np.ndarray:
    """Tell the pixels that hold no value: NaN, a declared invalid value, a number outside the valid range.

    Each number is compared exactly with the declared ones, as a number of the type of the image.

    Args:
        numbers: The numbers of a value image.
        pixel_values: The pixel values that its view declares.

    Returns:
        An array of booleans of the shape of ``numbers``, true where a pixel holds no value.
    """
    invalid = None
    if pixel_values is not None and pixel_values.invalid_values:
        invalid = _as_type(pixel_values.invalid_values, numbers.dtype)
    valid_range = pixel_values.valid_range if pixel_values is not None else None
    # Compared a chunk of rows at a time: ``isin`` and the 64-bit copy of floating-point numbers that
    # ``_compare`` makes take up to 8 bytes a pixel, which stays the size of one chunk.
    image = numbers.reshape(1) if numbers.ndim == 0 else numbers
    empty = np.empty(image.shape, dtype=bool)
    for rows in _chunks_of_rows(image):
        chunk, part = image[rows], empty[rows]
        if chunk.dtype.kind == "f":
            np.isnan(chunk, out=part)
        else:
            part.fill(False)
        if invalid is not None:
            part |= np.isin(chunk, invalid)
        if valid_range is not None:
            part |= _compare(chunk, "<", valid_range[0])
            part |= _compare(chunk, ">", valid_range[1])
    return empty.reshape(numbers.shape)


def _chunks_of_rows(image: np.ndarray) -> Iterator[slice]:
    """The slices of the first axis of an image that hold about ``_GRAY_CHUNK`` pixels each, one row at least."""
    pixels_per_row = image.size // image.shape[0] if image.shape[0] else 1
    rows_per_chunk = max(1, _GRAY_CHUNK // max(1, pixels_per_row))
    for start in range(0, image.shape[0], rows_per_chunk):
        yield slice(start, start + rows_per_chunk)


def _as_type(values: list[int | float], dtype: np.dtype) -> np.ndarray:
    """The numbers of a declaration, as numbers of the type of an image, each converted on its own."""
    if dtype.kind in "iu":
        return np.array([int(value) for value in values], dtype=dtype)
    return np.array([float(value) for value in values], dtype=dtype)


def _compare(numbers: np.ndarray, operator: str, bound: int | float) -> np.ndarray:
    """Compare each number with a bound exactly, ``<`` or ``>``, whatever their types."""
    below = operator == "<"
    if numbers.dtype.kind in "iu":
        # A whole number is below a bound when it is below its ceiling, above it when above its floor.
        threshold = math.ceil(bound) if below else math.floor(bound)
        limits = np.iinfo(numbers.dtype)
        if threshold > int(limits.max) or threshold < int(limits.min):
            return np.full(numbers.shape, (threshold > int(limits.max)) == below)
        scalar = np.array(threshold, dtype=numbers.dtype)
        return numbers < scalar if below else numbers > scalar
    values = numbers.astype(np.float64, copy=False)
    nearest = float(bound)  # a whole number beyond 2⁵³ rounds: compare with the float on its side
    if below:
        return values < nearest if nearest >= bound else values <= nearest
    return values > nearest if nearest <= bound else values >= nearest


def automatic_range(numbers: np.ndarray, pixel_values: PixelValues | None = None) -> tuple[int | float, int | float]:
    """The automatic range of a value image.

    It goes from the 1st to the 99th percentile of the valid, finite values, each taken by the nearest
    rank, so that it is one of these values; from the smallest to the largest when the two are equal.
    Values that all equal ``v`` give ``v`` to ``v + 1``, exactly for whole numbers, or to the next 64-bit
    floating-point number above ``v`` where adding 1 gives ``v`` again, or from the one below ``v`` where
    that one is not finite. No such value gives 0 to 1. The ends of an integer image are ``int``, of a
    floating-point image ``float``.

    Args:
        numbers: The numbers of a value image.
        pixel_values: The pixel values that its view declares, for the invalid values and the valid range.

    Returns:
        The minimum and the maximum.
    """
    return _automatic_range(numbers, pixel_values)[0]


def _automatic_range(
    numbers: np.ndarray, pixel_values: PixelValues | None
) -> tuple[tuple[int | float, int | float], bool]:
    """The automatic range, and whether the image holds two different valid, finite values."""
    flat = numbers.reshape(-1)
    keep = ~holds_no_value(flat, pixel_values)
    if flat.dtype.kind == "f":
        keep &= np.isfinite(flat)
    values = flat[keep]
    whole = flat.dtype.kind in "iu"
    if values.size == 0:
        return ((0, 1) if whole else (0.0, 1.0)), False
    count = values.size
    first, last = (count + 99) // 100 - 1, (99 * count + 99) // 100 - 1  # nearest ranks, from 0
    values.partition((first, last))  # in place: ``values`` is a copy already
    lowest, highest = values[first].item(), values[last].item()
    if lowest == highest:
        lowest, highest = values.min().item(), values.max().item()
    if lowest != highest:
        return (lowest, highest), True
    if whole:
        return (lowest, lowest + 1), False
    value = float(lowest)
    if value + 1.0 != value:
        return (value, value + 1.0), False
    above = math.nextafter(value, math.inf)
    if math.isfinite(above):
        return (value, above), False
    return (math.nextafter(value, -math.inf), value), False


def gray_levels(
    numbers: np.ndarray, value_range: tuple[int | float, int | float], pixel_values: PixelValues | None = None
) -> np.ndarray:
    """Paint a value image in gray on a range: the minimum and a pixel that holds no value black, the maximum white.

    A number between the two takes the nearest of the 256 levels, half up; one outside takes the
    nearer end. Every comparison is exact, a whole number of 64 bits included.

    Args:
        numbers: The numbers of a value image.
        value_range: The range, its minimum below its maximum.
        pixel_values: The pixel values that its view declares, for the pixels that hold no value.

    Returns:
        The gray levels, an array of ``uint8`` of the shape of ``numbers``.
    """
    lowest, highest = Fraction(value_range[0]), Fraction(value_range[1])
    # A number takes at least the level j when it reaches lowest + (j - 1/2) / 255 of the range.
    thresholds = [lowest + (highest - lowest) * (2 * level - 1) / 510 for level in range(1, 256)]
    whole = numbers.dtype.kind in "iu"
    if whole:
        limits = np.iinfo(numbers.dtype)
        ceilings = [math.ceil(threshold) for threshold in thresholds]
        reached = sum(ceiling <= int(limits.min) for ceiling in ceilings)  # by every number of the type
        between = [ceiling for ceiling in ceilings if int(limits.min) < ceiling <= int(limits.max)]
        steps = np.array(between, dtype=numbers.dtype)
    else:
        reached = 0
        steps = np.array([_float_at_or_above(threshold) for threshold in thresholds])
    # Painted a chunk of rows at a time: the levels of ``searchsorted`` (and, for floating-point numbers,
    # their 64-bit copy) take 8 bytes a pixel, which stays the size of one chunk.
    image = numbers.reshape(1) if numbers.ndim == 0 else numbers
    gray = np.empty(image.shape, dtype=np.uint8)
    for rows in _chunks_of_rows(image):
        chunk, painted = image[rows], gray[rows]
        levels = np.searchsorted(steps, chunk if whole else chunk.astype(np.float64, copy=False), side="right")
        np.add(levels, reached, out=painted, casting="unsafe")  # from 0 to 255
        painted[holds_no_value(chunk, pixel_values)] = 0
    return gray.reshape(numbers.shape)


def _float_at_or_above(value: Fraction) -> float:
    """The smallest 64-bit floating-point number that is not below ``value``."""
    nearest = float(value)
    return nearest if Fraction(nearest) >= value else math.nextafter(nearest, math.inf)
