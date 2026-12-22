# =================================
# Copyright: CEA-LIST/DIASI/SIALV
# Author : pixano@cea.fr
# License: CECILL-C
# =================================

"""The files of value images, made for the tests: a ``.npy``, a PNG, and a TIFF of any type, as bytes."""

from __future__ import annotations

import base64
import struct
from collections.abc import Callable
from io import BytesIO
from pathlib import Path

import numpy as np


DEPTH_IMAGES = Path(__file__).resolve().parents[3] / "tests" / "assets" / "depth_images"

_TIFF_VALUE_FORMATS = {3: "H", 4: "I", 16: "Q"}  # SHORT, LONG, LONG8
_SAMPLE_FORMATS = {"u": 1, "i": 2, "f": 3}


def npy_bytes(array: np.ndarray) -> bytes:
    """The ``.npy`` file of an array."""
    buffer = BytesIO()
    np.save(buffer, array, allow_pickle=False)
    return buffer.getvalue()


def png_bytes(array: np.ndarray, mode: str | None = None) -> bytes:
    """The PNG file of an array, as Pillow writes it: ``uint16`` makes a 16-bit gray PNG."""
    from PIL import Image

    image = Image.fromarray(array, mode=mode) if mode else Image.fromarray(array)
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def jpeg_bytes(size: tuple[int, int] = (16, 12)) -> bytes:
    """A JPEG photo of gradients."""
    from PIL import Image

    rows, columns = np.mgrid[0 : size[1], 0 : size[0]]
    pixels = np.stack([rows * 9 % 256, columns * 13 % 256, (rows + columns) * 5 % 256], axis=-1).astype(np.uint8)
    buffer = BytesIO()
    Image.fromarray(pixels).save(buffer, format="JPEG", quality=90)
    return buffer.getvalue()


def data_uri(payload: bytes, media_type: str) -> str:
    """A ``data:`` URI of bytes."""
    return f"data:{media_type};base64," + base64.b64encode(payload).decode()


def packbits(data: bytes) -> bytes:
    """``data`` compressed with PackBits (TIFF compression 32773), in literal runs of at most 128 bytes."""
    return b"".join(bytes([len(run) - 1]) + run for run in (data[i : i + 128] for i in range(0, len(data), 128)))


def tiff_bytes(
    array: np.ndarray,
    *,
    byte_order: str = "<",
    rows_per_strip: int | None = None,
    tile: tuple[int, int] | None = None,
    compression: int = 1,
    encode: Callable[[bytes], bytes] | None = None,
    photometric: int | None = 1,
    big: bool = False,
) -> bytes:
    """The TIFF file of a two-dimensional array of any type, its numbers stored uncompressed by default.

    Args:
        array: The numbers, rows by columns.
        byte_order: ``<`` for a little-endian file (``II``), ``>`` for a big-endian one (``MM``).
        rows_per_strip: The rows of each strip; all of them by default.
        tile: The width and the length of the tiles, to store tiles instead of strips.
        compression: The compression that the file declares.
        encode: What compresses each strip or tile as ``compression`` says, such as ``zlib.compress``
            for Deflate (8) or :func:`packbits` (32773). Without it, the numbers stay uncompressed,
            whatever ``compression`` says.
        photometric: The photometric interpretation, ``None`` to leave the tag out.
        big: Whether to write a BigTIFF.
    """
    array = np.asarray(array)
    height, width = array.shape
    stored = array.astype(array.dtype.newbyteorder(byte_order))
    if tile is None:
        step = rows_per_strip or height
        blocks = [stored[top : top + step].tobytes() for top in range(0, height, step)]
    else:
        tile_width, tile_length = tile
        down, across = -(-height // tile_length), -(-width // tile_width)
        padded = np.zeros((down * tile_length, across * tile_width), dtype=stored.dtype)
        padded[:height, :width] = stored
        blocks = [
            padded[
                row * tile_length : (row + 1) * tile_length, column * tile_width : (column + 1) * tile_width
            ].tobytes()
            for row in range(down)
            for column in range(across)
        ]
    if encode is not None:
        blocks = [encode(block) for block in blocks]
    position = 16 if big else 8
    offsets = []
    for block in blocks:
        offsets.append(position)
        position += len(block)
    offset_type = 16 if big else 4
    entries = [(256, 4, [width]), (257, 4, [height]), (258, 3, [array.dtype.itemsize * 8]), (259, 3, [compression])]
    if photometric is not None:
        entries.append((262, 3, [photometric]))
    entries.append((277, 3, [1]))
    if tile is None:
        entries += [(273, offset_type, offsets), (278, 4, [step]), (279, offset_type, [len(b) for b in blocks])]
    else:
        entries += [(322, 4, [tile[0]]), (323, 4, [tile[1]]), (324, offset_type, offsets)]
        entries.append((325, offset_type, [len(block) for block in blocks]))
    entries.append((339, 3, [_SAMPLE_FORMATS[array.dtype.kind]]))

    inline = 8 if big else 4
    extra_start = position + position % 2
    extra = bytearray()
    packed = []
    for tag, field_type, values in sorted(entries):
        data = struct.pack(f"{byte_order}{len(values)}{_TIFF_VALUE_FORMATS[field_type]}", *values)
        if len(data) <= inline:
            value = data.ljust(inline, b"\0")
        else:
            value = struct.pack(byte_order + ("Q" if big else "I"), extra_start + len(extra))
            extra += data + b"\0" * (len(data) % 2)
        packed.append(struct.pack(byte_order + ("HHQ" if big else "HHI"), tag, field_type, len(values)) + value)
    ifd_offset = extra_start + len(extra)
    marker = b"II" if byte_order == "<" else b"MM"
    if big:
        head = marker + struct.pack(byte_order + "HHHQ", 43, 8, 0, ifd_offset)
        ifd = struct.pack(byte_order + "Q", len(packed)) + b"".join(packed) + struct.pack(byte_order + "Q", 0)
    else:
        head = marker + struct.pack(byte_order + "HI", 42, ifd_offset)
        ifd = struct.pack(byte_order + "H", len(packed)) + b"".join(packed) + struct.pack(byte_order + "I", 0)
    return head + b"".join(blocks) + b"\0" * (extra_start - position) + bytes(extra) + ifd


def pillow_tiff_bytes(array: np.ndarray, **options) -> bytes:
    """The TIFF file of an array, as Pillow writes it."""
    from PIL import Image

    buffer = BytesIO()
    Image.fromarray(array).save(buffer, format="TIFF", **options)
    return buffer.getvalue()
