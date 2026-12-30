# =================================
# Copyright: CEA-LIST/DIASI/SIALV
# Author : pixano@cea.fr
# License: CECILL-C
# =================================

"""The files of value images, made for the tests: a ``.npy``, a PNG, and a TIFF of any type, as bytes."""

from __future__ import annotations

import base64
import struct
import zlib
from collections.abc import Callable, Collection, Sequence
from io import BytesIO
from pathlib import Path

import numpy as np


DEPTH_IMAGES = Path(__file__).resolve().parents[3] / "tests" / "assets" / "depth_images"

# BYTE, ASCII, SHORT, LONG, SBYTE, SSHORT, SLONG, LONG8, SLONG8
_TIFF_VALUE_FORMATS = {1: "B", 2: "B", 3: "H", 4: "I", 6: "b", 8: "h", 9: "i", 16: "Q", 17: "q"}
# Where a value of a tag lies that ``tiff_bytes`` writes past the end of the file: past that of any file of the tests.
_PAST_THE_END = 0x7FFF0000
_SAMPLE_FORMATS = {"u": 1, "i": 2, "f": 3}
# Each byte with its bits in reverse order, as a TIFF of fill order 2 stores it.
_BITS_REVERSED = np.array([int(f"{byte:08b}"[::-1], 2) for byte in range(256)], dtype=np.uint8)
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
# The passes of an interlaced PNG (Adam7), in order: the row and the column of the first pixel of each, and the rows
# and the columns from one of its pixels to the next, as the PNG specification gives them.
_ADAM7 = ((0, 0, 8, 8), (0, 4, 8, 8), (4, 0, 8, 4), (0, 2, 4, 4), (2, 0, 4, 2), (0, 1, 2, 2), (1, 0, 2, 1))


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


def png_chunk(name: bytes, data: bytes) -> bytes:
    """A chunk of a PNG: the length of its data, its type, its data and its CRC."""
    return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))


def png_rows(array: np.ndarray, *, interlaced: bool = False) -> list[bytes]:
    """The rows of the image data of the gray PNG of an array of ``uint8`` or ``uint16``, before its compression.

    Each row of each pass, in order, is the byte of its filter, None, then its numbers, a ``uint16`` one most
    significant byte first. An interlaced PNG stores its pixels in the seven passes of Adam7, where a pass that
    holds no pixel takes no byte; any other in one pass of all its rows.
    """
    array = np.asarray(array)
    stored = array.astype(array.dtype.newbyteorder(">"))
    passes = _ADAM7 if interlaced else ((0, 0, 1, 1),)
    held = [stored[top::down, left::across] for top, left, down, across in passes]
    return [b"\0" + row.tobytes() for numbers in held if numbers.size for row in numbers]


def png_header(array: np.ndarray, *, interlaced: bool = False, filter_method: int = 0) -> bytes:
    """The data of the IHDR chunk of the gray PNG of an array of ``uint8`` or ``uint16``.

    Gray (color type 0), compression method 0, the filter method, then the interlace method: 1 for Adam7.
    """
    rows, columns = np.asarray(array).shape
    depth = np.asarray(array).dtype.itemsize * 8
    return struct.pack(">IIBBBBB", columns, rows, depth, 0, 0, filter_method, int(interlaced))


def chunked_png_bytes(
    array: np.ndarray,
    *,
    interlaced: bool = False,
    height: int | None = None,
    stream: bytes | None = None,
    idat_size: int | None = None,
    idat: Sequence[bytes] | None = None,
    before: bytes = b"",
    after: bytes = b"",
) -> bytes:
    """The gray PNG file of an array of ``uint8`` or ``uint16``, written chunk by chunk.

    Args:
        array: The numbers, rows by columns.
        interlaced: Whether to store the pixels in the seven passes of Adam7, which Pillow does not write.
        height: The rows that the IHDR chunk says, those of ``array`` by default.
        stream: The zlib stream of the image data, the rows of :func:`png_rows` compressed by default.
        idat_size: The bytes of the stream that each IDAT chunk holds, all of them in one by default.
        idat: The data of each IDAT chunk, an empty one included, in place of ``stream`` and ``idat_size``.
        before: The chunks between the IHDR chunk and the image data.
        after: The chunks after the image data, before the IEND chunk.
    """
    array = np.asarray(array)
    header = bytearray(png_header(array, interlaced=interlaced))
    if height is not None:
        header[4:8] = struct.pack(">I", height)
    if idat is None:
        if stream is None:
            stream = zlib.compress(b"".join(png_rows(array, interlaced=interlaced)))
        step = idat_size or max(1, len(stream))
        idat = [stream[at : at + step] for at in range(0, len(stream), step)]
    image_data = b"".join(png_chunk(b"IDAT", data) for data in idat)
    return _PNG_SIGNATURE + png_chunk(b"IHDR", bytes(header)) + before + image_data + after + png_chunk(b"IEND", b"")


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


def lzw(data: bytes) -> bytes:
    """``data`` compressed with the LZW of TIFF (compression 5), as libtiff writes it (``LZWEncode``, ``tif_lzw.c``).

    The codes start with the code that clears the table, 256, and end with the end code, 257, of 9 bits at first,
    the most significant bit first. Each code but the first after a clear adds a string to the table, and the codes
    after it take one bit more once the table would reach the largest code of their length; a full table is cleared.
    """
    clear, end, first_string, longest_code = 256, 257, 258, 4095
    codes: list[tuple[int, int]] = [(clear, 9)]
    table = {bytes([byte]): byte for byte in range(256)}
    next_code, bits = first_string, 9

    def added() -> None:
        nonlocal table, next_code, bits
        next_code += 1
        if next_code == longest_code - 1:  # the table is full
            codes.append((clear, bits))
            table = {bytes([byte]): byte for byte in range(256)}
            next_code, bits = first_string, 9
        elif next_code > (1 << bits) - 1:
            bits += 1

    string = b""
    for byte in data:
        longer = string + bytes([byte])
        if longer in table:
            string = longer
            continue
        codes.append((table[string], bits))
        table[longer] = next_code
        added()
        string = bytes([byte])
    if string:
        codes.append((table[string], bits))
        added()
    codes.append((end, bits))
    written = "".join(f"{code:0{width}b}" for code, width in codes)
    written += "0" * (-len(written) % 8)
    return int(written, 2).to_bytes(len(written) // 8, "big")


def predicted(block: np.ndarray, predictor: int) -> bytes:
    """The bytes of a strip or a tile of numbers, rows by columns in the byte order of the file, as a predictor of
    TIFF writes them before the compression, as libtiff writes them (``horDiff16``, ``fpDiff``, ``tif_predict.c``).

    Horizontal differencing (2) writes each number of a row less the one before it, as a whole number of its size, a
    floating-point number by its bits, in the byte order of the file. The floating-point predictor (3) writes a row as
    the most significant byte of each of its numbers, then the next byte of each, and so on, then each byte less the
    one before it, whatever the byte order of the file.
    """
    rows, columns = block.shape
    if predictor == 2:
        unsigned = block.view(np.dtype(f"u{block.dtype.itemsize}").newbyteorder(block.dtype.byteorder))
        numbers = unsigned.astype(unsigned.dtype.newbyteorder("="))
        numbers[:, 1:] = numbers[:, 1:] - numbers[:, :-1]  # modulo 2 to the power of their bits
        return numbers.astype(unsigned.dtype).tobytes()
    assert predictor == 3, predictor
    most_significant_first = block.astype(block.dtype.newbyteorder(">")).view(np.uint8)
    planes = most_significant_first.reshape(rows, columns, block.dtype.itemsize).transpose(0, 2, 1)
    planes = planes.reshape(rows, columns * block.dtype.itemsize)
    planes[:, 1:] = planes[:, 1:] - planes[:, :-1]  # modulo 256
    return planes.tobytes()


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
    orientation: int | None = None,
    xmp: bytes | str | None = None,
    fill_order: int | None = None,
    predictor: int | None = None,
    byte_counts: Sequence[int] | bool = True,
    offsets: Sequence[int] | None = None,
    extra_entries: Sequence[tuple[int, int, Sequence[int]]] = (),
    drop_tags: Collection[int] = (),
    past_the_end: Collection[int] = (),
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
        orientation: The Orientation tag, from 1 to 8, ``None`` to leave it out. The numbers are
            stored in the order of ``array`` whatever it says.
        xmp: An XMP packet (tag 700): bytes, stored as BYTE as the TIFF specification says, or a string,
            stored as ASCII as some writers do; ``None`` to leave it out.
        fill_order: The FillOrder tag, ``None`` to leave it out. With 2, the bits of each byte of the
            strips or tiles are stored in reverse order, compressed or not, as libtiff stores them.
        predictor: The Predictor tag, 2 or 3, ``None`` to leave it out: each strip or tile is written as
            the predictor writes it (:func:`predicted`) before ``encode`` compresses it.
        byte_counts: The StripByteCounts or TileByteCounts tag: ``True`` for the bytes of each strip or
            tile, ``False`` to leave it out, or the counts to write.
        offsets: The StripOffsets or TileOffsets tag to write, where each strip or tile says that its data
            lies, in place of where the file writes it.
        extra_entries: Entries written after the others, in this order, as ``(tag, field type, values)``:
            a tag named twice, or of another field type.
        drop_tags: The tags of the entries that the file leaves out.
        past_the_end: The tags whose values the file says lie past its end, values that do not fit in
            their entry.
    """
    array = np.asarray(array)
    height, width = array.shape
    stored = array.astype(array.dtype.newbyteorder(byte_order))
    if tile is None:
        step = rows_per_strip or height
        numbers = [stored[top : top + step] for top in range(0, height, step)]
    else:
        tile_width, tile_length = tile
        down, across = -(-height // tile_length), -(-width // tile_width)
        padded = np.zeros((down * tile_length, across * tile_width), dtype=stored.dtype)
        padded[:height, :width] = stored
        numbers = [
            padded[row * tile_length : (row + 1) * tile_length, column * tile_width : (column + 1) * tile_width]
            for row in range(down)
            for column in range(across)
        ]
    blocks = [block.tobytes() if predictor is None else predicted(block, predictor) for block in numbers]
    if encode is not None:
        blocks = [encode(block) for block in blocks]
    if fill_order == 2:
        blocks = [_BITS_REVERSED[np.frombuffer(block, dtype=np.uint8)].tobytes() for block in blocks]
    position = 16 if big else 8
    starts = []
    for block in blocks:
        starts.append(position)
        position += len(block)
    offset_type = 16 if big else 4
    entries = [(256, 4, [width]), (257, 4, [height]), (258, 3, [array.dtype.itemsize * 8]), (259, 3, [compression])]
    if photometric is not None:
        entries.append((262, 3, [photometric]))
    if fill_order is not None:
        entries.append((266, 3, [fill_order]))
    if orientation is not None:
        entries.append((274, 3, [orientation]))
    if isinstance(xmp, bytes):
        entries.append((700, 1, list(xmp)))
    elif xmp is not None:
        entries.append((700, 2, list(xmp.encode() + b"\0")))  # ASCII ends with a NUL
    if predictor is not None:
        entries.append((317, 3, [predictor]))
    entries.append((277, 3, [1]))
    counts = [len(block) for block in blocks] if byte_counts is True else list(byte_counts or [])
    said = starts if offsets is None else list(offsets)
    if tile is None:
        entries += [(273, offset_type, said), (278, 4, [step])]
        if byte_counts is not False:
            entries.append((279, offset_type, counts))
    else:
        entries += [(322, 4, [tile[0]]), (323, 4, [tile[1]]), (324, offset_type, said)]
        if byte_counts is not False:
            entries.append((325, offset_type, counts))
    entries.append((339, 3, [_SAMPLE_FORMATS[array.dtype.kind]]))
    entries = [entry for entry in sorted(entries) if entry[0] not in drop_tags] + list(extra_entries)

    inline = 8 if big else 4
    extra_start = position + position % 2
    extra = bytearray()
    packed = []
    for tag, field_type, values in entries:
        data = struct.pack(f"{byte_order}{len(values)}{_TIFF_VALUE_FORMATS[field_type]}", *values)
        if len(data) <= inline:
            assert tag not in past_the_end, f"the values of the tag {tag} fit in its entry"
            value = data.ljust(inline, b"\0")
        else:
            pointer = _PAST_THE_END if tag in past_the_end else extra_start + len(extra)
            value = struct.pack(byte_order + ("Q" if big else "I"), pointer)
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
