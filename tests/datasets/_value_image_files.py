# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Value-image files for the tests: `.npy`, TIFF and PNG files of every type, in both byte orders.

Pillow and OpenCV write the TIFFs of few of these types, so the tests write their own, in strips or
in tiles, classic or BigTIFF, without compression or compressed with LZW, Deflate or PackBits
(`lzw_compressed`, `deflated`, `packed_bits`), or the LZW of the first TIFFs (`old_lzw_compressed`),
with a predictor, a fill order, data that strips or tiles share, and the offsets and the byte counts
that a broken writer leaves;
`write_turned_tiff` has Pillow compress one whose orientation turns it, and `write_entries` gives a
tag of a TIFF the entries that a broken writer leaves. Neither writes an interlaced PNG:
`write_interlaced_png` writes one, and `rewrite_png` gives a PNG the header or the image data that a
broken writer leaves. `peak_allocation` measures the memory that reading them takes.
"""

import math
import struct
import tracemalloc
import zlib
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import PIL.Image


#: numpy's names of the types that a view may declare (DATA-62).
PIXEL_TYPES = (
    "int8",
    "int16",
    "int32",
    "int64",
    "uint8",
    "uint16",
    "uint32",
    "uint64",
    "float16",
    "float32",
    "float64",
)

#: Little-endian and big-endian.
BYTE_ORDERS = ("<", ">")

_SAMPLE_FORMATS = {"u": 1, "i": 2, "f": 3}
_FIELD_FORMATS = {3: "H", 4: "I", 16: "Q"}
# Each byte with its bits in the reverse order, as a TIFF of the FillOrder 2 stores them.
_REVERSED_BITS = bytes(int(f"{byte:08b}"[::-1], 2) for byte in range(256))
# The LZW of TIFF: the codes that clear the table and that end the data, the first code of a string of two bytes or
# more, codes of 9 to 12 bits, and the code past which libtiff clears a full table.
_LZW_CLEAR, _LZW_END, _LZW_FIRST_STRING = 256, 257, 258
_LZW_MIN_BITS, _LZW_MAX_BITS = 9, 12
_LZW_FULL_TABLE = (1 << _LZW_MAX_BITS) - 2


def pixels_of(dtype: str, height: int = 5, width: int = 7) -> np.ndarray:
    """Pixels of a type, with its smallest and its largest number, and others between."""
    kind = np.dtype(dtype).kind
    limits = np.finfo(dtype) if kind == "f" else np.iinfo(dtype)
    pixels = np.arange(height * width).reshape(height, width).astype(dtype)
    pixels[0, 0], pixels[-1, -1] = limits.min, limits.max
    return pixels


def save_npy(path: Path, pixels: np.ndarray, byteorder: str = "<") -> Path:
    """Save an array as a `.npy`, its numbers in the byte order given."""
    np.save(path, pixels.astype(pixels.dtype.newbyteorder(byteorder)))
    return path


def write_npy_header(path: Path, descr: str, shape: tuple[int, ...], data: int) -> Path:
    """Write a `.npy` of version 1.0 whose header gives this type and this shape, whatever they are.

    numpy writes no header of a negative axis, nor one that more numbers follow than the file holds:
    the tests write them by hand.

    Args:
        path: The file to write.
        descr: numpy's description of the type of its numbers, such as `<u2`.
        shape: The shape that its header gives.
        data: How many bytes of zeros follow the header.

    Returns:
        The path.
    """
    header = f"{{'descr': '{descr}', 'fortran_order': False, 'shape': {shape}, }}\n"
    path.write_bytes(b"\x93NUMPY\x01\x00" + len(header).to_bytes(2, "little") + header.encode() + bytes(data))
    return path


#: How a copy, a program or a disk breaks a `.npy`, as `break_npy` breaks it: its file cut short, or its
#: header giving a negative axis, or not parsing. Such a file says nothing of the files beside it (IO-143).
BROKEN_NPY = ("cut-short", "negative-axis", "header-does-not-parse")


def break_npy(path: Path, how: str) -> Path:
    """Break a `.npy` of 5 rows of 7 uint16 numbers, as `BROKEN_NPY` names it.

    Args:
        path: The file, as `save_npy` writes `pixels_of("uint16")`.
        how: One of `BROKEN_NPY`.

    Returns:
        The path.
    """
    if how == "cut-short":
        path.write_bytes(path.read_bytes()[:-2])
    elif how == "negative-axis":
        write_npy_header(path, "<u2", (-5, 7), 70)
    elif how == "header-does-not-parse":
        path.write_bytes(path.read_bytes().replace(b"'<u2'", b"'<u2 ", 1))  # a string left open
    else:
        raise ValueError(f"No such way to break a .npy: {how!r}")
    return path


def write_tiff(
    path: Path,
    pixels: np.ndarray,
    byteorder: str = "<",
    *,
    rows_per_strip: int | None = None,
    tile: tuple[int, int] | None = None,
    bigtiff: bool = False,
    compression: int = 1,
    extra_tags: dict[int, tuple[int, list[int]]] | None = None,
    encode: Callable[[bytes], bytes] | None = None,
    predictor: int = 1,
    fill_order: int = 1,
    byte_counts: Callable[[list[int]], list[int]] | None = None,
    data_of: list[int] | None = None,
    offsets: Callable[[list[int]], list[int]] | None = None,
) -> Path:
    """Write a TIFF of one image, of the type of `pixels`, in the byte order given.

    The strips or the tiles come last, in their order: a file cut short cuts the last one.

    Args:
        path: The file to write.
        pixels: Rows of numbers, or rows of pixels of several numbers.
        byteorder: `<` or `>`.
        rows_per_strip: The rows of each strip; one strip when omitted.
        tile: The width and the length of each tile, which replace the strips.
        bigtiff: Write a BigTIFF.
        compression: The compression that the file says; the data is written as `encode` gives it.
        extra_tags: Tags that the file says, by number, with their field type (3 for SHORT, 4 for LONG)
            and their values, which replace the ones written otherwise: no value writes a tag of count 0.
        encode: What gives the data of each strip or tile from its numbers, such as `zlib.compress`; the
            numbers are written as they are when omitted.
        predictor: The Predictor that the file says, when not 1. Of 2, horizontal differencing, each row of
            a strip or a tile holds its first number, then the difference of each number from the one before, as
            whole numbers of their size; of 3, the floating-point predictor, each row holds the most significant
            byte of each number, then the next byte of each, and so on, each byte less the one before it.
        fill_order: The FillOrder that the file says, when not 1. Of 2, the bits of each byte of the data of each
            strip or tile are in the reverse order, as `encode` gives them.
        byte_counts: What gives the byte counts that the file says from those of the data of the strips or the
            tiles, as a broken writer or a copy cut short leaves them; the data stays as it is.
        data_of: Of each strip or tile, the one whose data it holds: the file says the offset and the byte count of
            that one, and holds only the data that one holds, as a writer that shares data leaves it. Each then gives
            the numbers of that one, a last strip of fewer rows the first rows of them. Each holds its own when
            omitted.
        offsets: What gives the offsets that the file says from those of the data of the strips or the tiles, as a
            broken writer leaves them; the data stays as it is.

    Returns:
        The path.
    """
    height, width = pixels.shape[:2]
    channels = 1 if pixels.ndim == 2 else pixels.shape[2]
    file_type = pixels.dtype.newbyteorder(byteorder)
    tags: dict[int, tuple[int, list[int]]] = {
        256: (4, [width]),
        257: (4, [height]),
        258: (3, [pixels.dtype.itemsize * 8] * channels),
        259: (3, [compression]),
        262: (3, [1 if channels == 1 else 2]),
        277: (3, [channels]),
        284: (3, [1]),
        339: (3, [_SAMPLE_FORMATS[pixels.dtype.kind]] * channels),
    }
    if predictor != 1:
        tags[317] = (3, [predictor])
    if fill_order != 1:
        tags[266] = (3, [fill_order])
    if tile is None:
        rows = rows_per_strip or height
        chunks = [_part_bytes(pixels[top : top + rows], file_type, predictor) for top in range(0, height, rows)]
        tags[278] = (4, [rows])
        offsets_tag, counts_tag = 273, 279
    else:
        tile_width, tile_length = tile
        padded = np.zeros(
            (math.ceil(height / tile_length) * tile_length, math.ceil(width / tile_width) * tile_width)
            + pixels.shape[2:],
            dtype=pixels.dtype,
        )
        padded[:height, :width] = pixels
        chunks = [
            _part_bytes(padded[top : top + tile_length, left : left + tile_width], file_type, predictor)
            for top in range(0, padded.shape[0], tile_length)
            for left in range(0, padded.shape[1], tile_width)
        ]
        tags[322], tags[323] = (3, [tile_width]), (3, [tile_length])
        offsets_tag, counts_tag = 324, 325
    tags.update(extra_tags or {})
    data_of = data_of if data_of is not None else list(range(len(chunks)))
    # The data that the file holds, of each strip or tile that one holds the data of, in their order.
    held = {index: chunks[index] for index in sorted(set(data_of))}
    if encode is not None:
        held = {index: encode(chunk) for index, chunk in held.items()}
    if fill_order == 2:
        held = {index: chunk.translate(_REVERSED_BITS) for index, chunk in held.items()}
    counts = [len(held[index]) for index in data_of]
    tags[counts_tag] = (4, byte_counts(counts) if byte_counts is not None else counts)
    offset_type = 16 if bigtiff else 4
    tags[offsets_tag] = (offset_type, [0] * len(chunks))

    count_format, offset_format, inline = ("Q", "Q", 8) if bigtiff else ("H", "I", 4)
    header = b"II" if byteorder == "<" else b"MM"
    header += struct.pack(byteorder + "HHHQ", 43, 8, 0, 16) if bigtiff else struct.pack(byteorder + "HI", 42, 8)

    def packed(field_type: int, values: list[int]) -> bytes:
        return struct.pack(byteorder + _FIELD_FORMATS[field_type] * len(values), *values)

    ifd_size = (
        struct.calcsize(byteorder + count_format)
        + len(tags) * (20 if bigtiff else 12)
        + struct.calcsize(byteorder + offset_format)
    )
    extra_offset = len(header) + ifd_size
    extra_size = sum(len(packed(*field)) for field in tags.values() if len(packed(*field)) > inline)
    position, starts = extra_offset + extra_size, {}
    for index, chunk in held.items():
        starts[index] = position
        position += len(chunk)
    located = [starts[index] for index in data_of]
    tags[offsets_tag] = (offset_type, offsets(located) if offsets is not None else located)

    ifd, extra = struct.pack(byteorder + count_format, len(tags)), b""
    for tag, (field_type, values) in sorted(tags.items()):
        value = packed(field_type, values)
        ifd += struct.pack(byteorder + "HH" + ("Q" if bigtiff else "I"), tag, field_type, len(values))
        if len(value) <= inline:
            ifd += value.ljust(inline, b"\0")
        else:
            ifd += struct.pack(byteorder + offset_format, extra_offset + len(extra))
            extra += value
    ifd += struct.pack(byteorder + offset_format, 0)
    path.write_bytes(header + ifd + extra + b"".join(held.values()))
    return path


def _part_bytes(part: np.ndarray, file_type: np.dtype, predictor: int) -> bytes:
    """The bytes of the numbers of a strip or a tile, in the type of the file, as its predictor stores them."""
    numbers = part.astype(file_type)
    if predictor == 2:
        # As whole numbers of their size, whose differences wrap around, in the byte order of the file.
        whole = numbers.view(np.dtype(f"u{file_type.itemsize}").newbyteorder(file_type.byteorder))
        numbers = np.diff(whole, axis=1, prepend=np.zeros_like(whole[:, :1])).astype(whole.dtype)
    elif predictor == 3:
        # The bytes of each number, the most significant first, whatever the byte order of the file.
        rows = part.shape[0]
        planes = np.ascontiguousarray(
            part.astype(part.dtype.newbyteorder(">")).view(np.uint8).reshape(rows, -1, part.dtype.itemsize)
        ).transpose(0, 2, 1)
        planes = planes.reshape(rows, -1)
        numbers = np.diff(planes, axis=1, prepend=np.zeros_like(planes[:, :1]))
    return numbers.tobytes()


def packed_bits(data: bytes) -> bytes:
    """Compress bytes with PackBits (TIFF 6.0), as runs of 128 bytes at most, each after its length less 1."""
    return b"".join(bytes([len(data[at : at + 128]) - 1]) + data[at : at + 128] for at in range(0, len(data), 128))


def lzw_compressed(data: bytes, leading_clears: int = 0) -> bytes:
    """Compress bytes with the LZW of TIFF 6.0, as libtiff writes it (`LZWEncode`, `tif_lzw.c`).

    Codes of 9 to 12 bits, the most significant bit first, which start by clearing the table and end with the end
    code. A code is one bit longer once the table holds a string past the largest code of its length, and the table
    is cleared once full.

    Args:
        data: The bytes.
        leading_clears: How many more codes that clear the table start the data, as a writer may leave them: each
            takes 9 bits, and gives nothing.
    """
    codes: list[tuple[int, int]] = [(_LZW_CLEAR, _LZW_MIN_BITS)] * (1 + leading_clears)
    table: dict[bytes, int] = {}
    next_code, width, string = _LZW_FIRST_STRING, _LZW_MIN_BITS, b""

    def add_string() -> None:
        nonlocal next_code, width, table
        next_code += 1
        if next_code == _LZW_FULL_TABLE:
            codes.append((_LZW_CLEAR, width))
            table, next_code, width = {}, _LZW_FIRST_STRING, _LZW_MIN_BITS
        elif next_code > (1 << width) - 1:
            width += 1

    for byte in data:
        longer = string + bytes([byte])
        if len(longer) == 1 or longer in table:
            string = longer
            continue
        codes.append((table.get(string, string[0]), width))
        table[longer] = next_code
        add_string()
        string = bytes([byte])
    if string:
        codes.append((table.get(string, string[0]), width))
        add_string()
    codes.append((_LZW_END, width))
    return _packed_codes(codes, most_significant_first=True)


def old_lzw_compressed(data: bytes) -> bytes:
    """Compress a few bytes with the LZW of the TIFFs before TIFF 5.0, which libtiff still reads (`LZWDecodeCompat`).

    Its codes start with their least significant bit: the data starts with 0, then an odd byte. Each byte is a code
    of 9 bits of its own, after a clear and before the end code: the table never holds the strings of codes of more
    bits, which this LZW makes longer later.
    """
    assert len(data) < (1 << _LZW_MIN_BITS) - _LZW_FIRST_STRING
    codes = [(_LZW_CLEAR, _LZW_MIN_BITS), *((byte, _LZW_MIN_BITS) for byte in data), (_LZW_END, _LZW_MIN_BITS)]
    return _packed_codes(codes, most_significant_first=False)


def _packed_codes(codes: list[tuple[int, int]], *, most_significant_first: bool) -> bytes:
    """The bytes of codes of these lengths, one after the other, their last byte filled with zeros."""
    if most_significant_first:
        bits = "".join(f"{code:0{width}b}" for code, width in codes)
        return int(bits.ljust(-(-len(bits) // 8) * 8, "0"), 2).to_bytes(-(-len(bits) // 8), "big")
    value, length = 0, 0
    for code, width in codes:
        value |= code << length
        length += width
    return value.to_bytes(-(-length // 8), "little")


def write_turned_tiff(path: Path, pixels: np.ndarray, orientation: int, compression: str = "tiff_lzw") -> Path:
    """Write a TIFF that Pillow compresses, whose Orientation tag turns or flips the image as it is shown.

    Pillow writes the pixels in their order, and the tag as it is given: OpenCV would turn or flip the
    numbers as the tag says, where every reader of value images keeps their order.

    Args:
        path: The file to write.
        pixels: Rows of numbers of a type that Pillow writes, such as uint8, uint16 or float32.
        orientation: The value of the Orientation tag, 1 to 8.
        compression: Pillow's name of the compression, such as `tiff_lzw`, `tiff_adobe_deflate` or `packbits`.

    Returns:
        The path.
    """
    PIL.Image.fromarray(pixels).save(path, compression=compression, tiffinfo={274: orientation})
    return path


def write_entries(path: Path, tag: int, *entries: tuple[int, int, bytes]) -> Path:
    """Write again the first image of a TIFF, with these entries of a tag in place of its own, as a broken writer.

    The new table of entries goes at the end of the file, sorted by tag, those of `tag` in the order given, and
    the header points to it: the numbers stay where they are. libtiff warns of a tag that the table names twice,
    and reads its first entry.

    Args:
        path: A TIFF of one image, classic or BigTIFF, in either byte order, written again.
        tag: The tag whose entries are replaced.
        entries: Each a field type, a count, and the value field as the file holds it, in its byte order: the
            values, or the offset where they lie. Zeros fill the rest of the field. None leaves the tag out.

    Returns:
        The path.
    """
    data = bytearray(path.read_bytes())
    order = "<" if data[:2] == b"II" else ">"
    big = struct.unpack_from(order + "H", data, 2)[0] == 43
    offset_format, listed_format, entry_format = ("Q", "Q", "HHQ8s") if big else ("I", "H", "HHI4s")
    header_offset, field_size = (8, 8) if big else (4, 4)
    (ifd,) = struct.unpack_from(order + offset_format, data, header_offset)
    (listed,) = struct.unpack_from(order + listed_format, data, ifd)
    first, entry_size = ifd + struct.calcsize(order + listed_format), struct.calcsize(order + entry_format)
    kept = [struct.unpack_from(order + entry_format, data, first + entry_size * index) for index in range(listed)]
    added = [(tag, field_type, count, field.ljust(field_size, b"\0")) for field_type, count, field in entries]
    # `sorted` keeps the order of the entries of one tag.
    table = sorted([entry for entry in kept if entry[0] != tag] + added, key=lambda entry: entry[0])
    data += bytes(len(data) % 2)  # a table of entries starts on a word boundary
    struct.pack_into(order + offset_format, data, header_offset, len(data))
    data += struct.pack(order + listed_format, len(table))
    data += b"".join(struct.pack(order + entry_format, *entry) for entry in table)
    data += bytes(field_size)  # no next image
    path.write_bytes(bytes(data))
    return path


#: The first bytes of a PNG, before its chunks.
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
#: A chunk of a PNG: its length and its type, its data, then the CRC of its type and its data.
_PNG_CHUNK_HEAD = struct.Struct(">I4s")
#: The CRC of a chunk, and the width and the height of the image in the IHDR chunk.
_PNG_NUMBER = struct.Struct(">I")
#: Where the data of the IHDR chunk holds the height, after the width.
_PNG_HEIGHT_AT = 4
#: The data of the IHDR chunk: the width, the height, the bits of a number, the color type, then the methods of
#: compression, of filtering, and of interlacing.
_PNG_HEADER = struct.Struct(">IIBBBBB")
_PNG_GRAY, _PNG_DEFLATE, _PNG_ADAPTIVE_FILTERS, _PNG_ADAM7 = 0, 0, 0, 1
#: The passes of Adam7, in the order that the data of an interlaced PNG holds them: the column and the row of the
#: first pixel of each, then the columns and the rows from one of its pixels to the next.
_ADAM7_PASSES = ((0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4), (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2))


def png_rows(pixels: np.ndarray, *, interlaced: bool = False) -> list[bytes]:
    """The rows that the image data of a gray PNG of these pixels inflates to, in the order that the data holds them.

    Each starts with the byte of the filter None, 0, and holds its numbers most significant byte first, as PNG
    stores them. An interlaced PNG holds the passes of Adam7 that hold pixels one after the other, each by its rows.
    """
    stored = pixels.astype(pixels.dtype.newbyteorder(">"))
    passes = [stored[top::down, left::across] for left, top, across, down in _ADAM7_PASSES] if interlaced else [stored]
    return [b"\0" + row.tobytes() for rows in passes if rows.size for row in rows]


def deflated(data: bytes, *, ends: bool = True) -> bytes:
    """zlib data of these bytes, for the IDAT chunks of a PNG, or a strip or a tile of a TIFF compressed with Deflate.

    Args:
        data: The bytes that the zlib data inflates to.
        ends: Whether the zlib data ends after them, with its Adler-32; else it runs out there, as a copy cut
            short leaves it: it is flushed to a byte, and nothing follows.

    Returns:
        The zlib data.
    """
    deflater = zlib.compressobj()
    return deflater.compress(data) + deflater.flush(zlib.Z_FINISH if ends else zlib.Z_SYNC_FLUSH)


def png_chunk(kind: bytes, data: bytes, *, crc: int | None = None) -> bytes:
    """A chunk of a PNG, its CRC computed, or the one given, as a broken writer leaves it."""
    crc = zlib.crc32(kind + data) if crc is None else crc
    return _PNG_CHUNK_HEAD.pack(len(data), kind) + data + _PNG_NUMBER.pack(crc)


def zlib_with_its_end_apart(data: bytes) -> tuple[bytes, bytes]:
    """zlib data of these bytes, in two parts: the Deflate data that gives them, then its end and its Adler-32.

    The first part ends with an empty stored block, as a writer that flushes leaves it; the second holds the last
    block, empty, then the Adler-32.
    """
    deflater = zlib.compressobj()
    return deflater.compress(data) + deflater.flush(zlib.Z_SYNC_FLUSH), deflater.flush(zlib.Z_FINISH)


def write_interlaced_png(path: Path, pixels: np.ndarray) -> Path:
    """Write a gray PNG of 8 or 16 bits whose rows are stored in the seven passes of Adam7, of the filter None.

    Args:
        path: The file to write.
        pixels: Rows of uint8 or uint16 numbers.

    Returns:
        The path.
    """
    height, width = pixels.shape
    bits = 8 * pixels.dtype.itemsize
    header = _PNG_HEADER.pack(width, height, bits, _PNG_GRAY, _PNG_DEFLATE, _PNG_ADAPTIVE_FILTERS, _PNG_ADAM7)
    data = deflated(b"".join(png_rows(pixels, interlaced=True)))
    chunks = (png_chunk(b"IHDR", header), png_chunk(b"IDAT", data), png_chunk(b"IEND", b""))
    path.write_bytes(_PNG_SIGNATURE + b"".join(chunks))
    return path


def _png_chunks(data: bytes) -> list[tuple[bytes, bytes]]:
    """The type and the data of each chunk of a PNG, in the order of the file."""
    chunks, at = [], len(_PNG_SIGNATURE)
    while at < len(data):
        length, kind = _PNG_CHUNK_HEAD.unpack_from(data, at)
        start = at + _PNG_CHUNK_HEAD.size
        chunks.append((kind, data[start : start + length]))
        at = start + length + _PNG_NUMBER.size
    return chunks


def png_image_data(path: Path) -> bytes:
    """The zlib data of the image of a PNG, from its IDAT chunks."""
    return b"".join(data for kind, data in _png_chunks(path.read_bytes()) if kind == b"IDAT")


def rewrite_png(
    path: Path,
    *,
    rows: int | None = None,
    data: list[bytes] | None = None,
    before: tuple[bytes, ...] = (),
    after: tuple[bytes, ...] = (),
) -> Path:
    """Write again a PNG, as a broken writer or a copy cut short leaves it: Pillow and OpenCV write none of these.

    Args:
        path: A PNG, written again.
        rows: The rows that its header says, in place of its own.
        data: The data of its IDAT chunks, one chunk each, in place of its own.
        before: Chunks, as `png_chunk` writes them, that go before its first IDAT chunk.
        after: Chunks that go after its last IDAT chunk.

    Returns:
        The path.
    """
    chunks: list[tuple[bytes, bytes]] = []
    placed = False
    for kind, chunk in _png_chunks(path.read_bytes()):
        if kind == b"IHDR" and rows is not None:
            chunk = chunk[:_PNG_HEIGHT_AT] + _PNG_NUMBER.pack(rows) + chunk[_PNG_HEIGHT_AT + _PNG_NUMBER.size :]
        if kind == b"IDAT" and data is not None:
            if not placed:
                # No data leaves no chunk, where the chunks of its image data were.
                chunks += [(b"IDAT", png_chunk(b"IDAT", piece)) for piece in data] or [(b"IDAT", b"")]
                placed = True
            continue
        chunks.append((kind, png_chunk(kind, chunk)))
    kinds = [kind for kind, _ in chunks]
    first = kinds.index(b"IDAT")
    last = len(kinds) - kinds[::-1].index(b"IDAT")
    written = [chunk for _, chunk in chunks]
    written = written[:first] + list(before) + written[first:last] + list(after) + written[last:]
    path.write_bytes(_PNG_SIGNATURE + b"".join(written))
    return path


def write_png_reaching_past_its_window(path: Path) -> np.ndarray:
    """Write a gray PNG of 1031 rows of 513 uint16 numbers, whose zlib data reaches back past the window of its header.

    Its rows take more than 1 MiB. Each repeats the one 4 rows before, 4108 bytes back, where its zlib header gives
    a window of 512 bytes; zlib, Pillow and the browser keep one of 32 KiB, whatever the header says. The data lies
    in IDAT chunks of 64 KiB.

    Args:
        path: The file to write.

    Returns:
        Its pixels.
    """
    block = np.random.default_rng(215).integers(0, 2**16, size=(4, 513), dtype=np.uint16)
    pixels = np.tile(block, (258, 1))[:1031]
    PIL.Image.fromarray(pixels).save(path)
    # A zlib header of the method Deflate, of a window of 2^9 bytes, without a preset dictionary, that passes its
    # check: (0x18 * 256 + 0x19) % 31 == 0.
    data = b"\x18\x19" + deflated(b"".join(png_rows(pixels)))[2:]
    rewrite_png(path, data=[data[at : at + (1 << 16)] for at in range(0, len(data), 1 << 16)])
    return pixels


def peak_allocation(function: Callable[..., Any], *args: Any) -> int:
    """The peak of the memory that a call allocates on top of what was allocated before it, in bytes."""
    tracing = tracemalloc.is_tracing()
    if not tracing:
        tracemalloc.start()
    try:
        tracemalloc.reset_peak()
        before = tracemalloc.get_traced_memory()[0]
        function(*args)
        return tracemalloc.get_traced_memory()[1] - before
    finally:
        if not tracing:
            tracemalloc.stop()
