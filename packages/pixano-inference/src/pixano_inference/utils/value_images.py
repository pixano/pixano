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
the ``.npy`` header, as numpy reads it, the PNG ``IHDR`` chunk, the TIFF tags. A ``.npy`` is read without pickles.

The numbers are those that the file stores, in the order that it stores them, as every reader of
Pixano gives them, or the file is refused with a message that says how to save it. Every reader reads
the header of a value image as the browser does, and takes a library only to decompress its data.

The tags of a TIFF give its type, its size, and where its strips or its tiles lie; its Orientation and
its PhotometricInterpretation change nothing. Each strip or tile holds the bytes that its byte count
gives, cut at the end of the file. Stored without compression, these bytes are its numbers, read here.
Compressed with LZW, Deflate or PackBits, they are decompressed by libtiff, under Pillow, from a copy
made in memory that holds them alone, as 8-bit samples that no mode of Pillow limits; the server then
undoes the predictor and reads the byte order of the numbers itself. Any other compression is refused.

A PNG gives the numbers of its first IHDR chunk, checked as libpng checks it, and of its IDAT chunks,
whatever its other chunks hold, as the browser reads them. Its image data is checked as zlib reads a
whole stream given to it in one call, and so is the filter of each row; Pillow then decodes it.

No global of Pillow decides anything, and none is changed, as the server reads several images at once:
the decompression-bomb check, which the pixel limit of the media policy replaces, is never run on a
value image, and what ``LOAD_TRUNCATED_IMAGES`` lets through is refused before Pillow decodes it.

Everything here works on numpy alone, Pillow being imported only to decode a PNG or a compressed TIFF.
"""

from __future__ import annotations

import ast
import math
import re
import struct
import tokenize
import zlib
from collections.abc import Sequence
from dataclasses import dataclass, field
from fractions import Fraction
from io import SEEK_END, BytesIO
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

# The versions of a ``.npy`` that numpy reads. Of the third, numpy writes the header in UTF-8, where it writes that
# of the others in Latin-1, and reads it so (``_header_size_info``, ``numpy/lib/_format_impl.py``); numpy 2 has no
# public function that reads it.
_NPY_FIRST_VERSION, _NPY_SECOND_VERSION, _NPY_UTF8_VERSION = (1, 0), (2, 0), (3, 0)
# Of a header of the third version: the bytes of its length, little-endian, and its keys.
_NPY_UTF8_LENGTH = struct.Struct("<I")
_NPY_HEADER_KEYS = frozenset({"descr", "fortran_order", "shape"})
# The longest header that numpy reads without pickles, in characters (``_MAX_HEADER_SIZE``).
_NPY_MAX_HEADER_SIZE = 10000
# What numpy raises on a damaged ``.npy``, or lets ``ast`` and ``tokenize`` raise on a damaged header, which it parses
# as Python, such as a dictionary keyed by a list or nested past what the parser takes: each is refused as a file that
# the server cannot read.
_NPY_DAMAGED = (
    ValueError,
    OSError,
    EOFError,
    SyntaxError,
    TypeError,
    RecursionError,
    MemoryError,
    tokenize.TokenError,
)

# The TIFF tags that give the type, the size and the layout of an image: the tags that the browser reads.
_WIDTH, _LENGTH, _BITS, _COMPRESSION, _PHOTOMETRIC, _FILL_ORDER = 256, 257, 258, 259, 262, 266
_STRIP_OFFSETS, _SAMPLES, _ROWS_PER_STRIP, _STRIP_BYTE_COUNTS, _PREDICTOR = 273, 277, 278, 279, 317
_TILE_WIDTH, _TILE_LENGTH, _TILE_OFFSETS, _TILE_BYTE_COUNTS, _SAMPLE_FORMAT = 322, 323, 324, 325, 339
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
        _STRIP_BYTE_COUNTS,
        _PREDICTOR,
        _TILE_WIDTH,
        _TILE_LENGTH,
        _TILE_OFFSETS,
        _TILE_BYTE_COUNTS,
        _SAMPLE_FORMAT,
    }
)
# The integer types of the TIFF fields: BYTE, SHORT, LONG, SBYTE, SSHORT, SLONG, IFD, LONG8, SLONG8, IFD8.
_TIFF_FIELD_TYPES = {1: "u1", 3: "u2", 4: "u4", 6: "i1", 8: "i2", 9: "i4", 13: "u4", 16: "u8", 17: "i8", 18: "u8"}
_TIFF_MAX_ENTRIES = 4096
# A value of a LONG8 or an IFD8 above the largest 64-bit signed number, kept as the largest: it lies past any file.
_INT64_MAX = np.iinfo(np.int64).max
# The kinds of numbers by SampleFormat, unsigned by default; and the Photometric of a palette, whose numbers stand
# for colors: a TIFF of one is an ordinary image.
_TIFF_SAMPLE_KINDS = {1: "uint", 2: "int", 3: "float"}
_TIFF_UNSIGNED_FORMAT = 1
_TIFF_PALETTE = 3
_TIFF_UNCOMPRESSED = 1
_TIFF_LZW = 5
_TIFF_REVERSED_FILL_ORDER = 2
_TIFF_NO_PREDICTOR, _TIFF_HORIZONTAL_PREDICTOR, _TIFF_FLOATING_POINT_PREDICTOR = 1, 2, 3


@dataclass(frozen=True)
class _TiffCodec:
    """A compression of TIFF that the server decompresses through libtiff.

    Attributes:
        name: Its name, as a message says it.
        max_expansion: The most bytes that one byte of its data gives: Deflate 1032 (a copy of 258 bytes for two
            codes of one bit each), LZW less than 4096 (each code takes 9 bits or more and gives a string of its
            table, which holds 4096 at most), PackBits 64 (a run of 128 bytes from 2). Data that must give more
            cannot be whole, and is refused before anything is allocated for it.
        takes_predictor: Whether libtiff undoes a predictor after it, as after LZW and Deflate: it reads past the
            Predictor tag of PackBits.
    """

    name: str
    max_expansion: int
    takes_predictor: bool


_DEFLATE = _TiffCodec("Deflate", 1032, takes_predictor=True)
# The compressions that every reader of value images decodes, by the number of their tag: LZW, Deflate, under its
# number and under the one that came before it, and PackBits.
_TIFF_CODECS = {
    _TIFF_LZW: _TiffCodec("LZW", 4096, takes_predictor=True),
    8: _DEFLATE,
    32946: _DEFLATE,
    32773: _TiffCodec("PackBits", 64, takes_predictor=False),
}
# Some compressions that it does not decode, by name. JPEG gives other numbers than it was given, and libjpeg makes up
# numbers for damaged data.
_TIFF_COMPRESSION_NAMES = {
    2: "CCITT RLE",
    3: "CCITT Group 3",
    4: "CCITT Group 4",
    6: "the JPEG of the first TIFFs",
    7: "JPEG",
    34712: "JPEG 2000",
    34887: "LERC",
    34925: "LZMA",
    50000: "ZSTD",
    50001: "WebP",
    50002: "JPEG XL",
}
# libtiff reads LZW data that starts with 0 then an odd byte, its bits reversed first for fill order 2, as the LZW of
# the TIFFs before TIFF 5.0, whose codes start with their least significant bit (``LZWPreDecode``, ``tif_lzw.c``):
# every reader of value images refuses it, as the browser does. No writer of today writes it.
_OLD_LZW_FIRST_BYTE = 0
# Each byte with its bits in reverse order, as a TIFF of fill order 2 stores its compressed data: as an array, and as
# the table of ``bytes.translate``.
_REVERSED_BITS = np.array([int(f"{byte:08b}"[::-1], 2) for byte in range(256)], dtype=np.uint8)
_REVERSED_BYTES = _REVERSED_BITS.tobytes()

# The copy of the strips or the tiles of a compressed TIFF that libtiff decompresses: a little-endian TIFF of 8-bit
# unsigned samples of one channel where 0 is black, so that no mode of Pillow limits the types of the numbers, with
# the compression and the fill order of the file, and no predictor, which the server undoes, or orientation. A
# classic TIFF holds offsets of 32 bits: a larger copy is a BigTIFF.
_COPY_BITS, _COPY_BLACK_IS_ZERO, _COPY_ONE_CHANNEL = 8, 1, 1
_CLASSIC_TIFF_MAX_SIZE = (1 << 32) - 1
# The field types of the entries of the copy: SHORT, LONG, and LONG8 for the offsets and the byte counts of a BigTIFF.
_SHORT, _LONG, _LONG8 = 3, 4, 16
# Pillow decodes the strips of a TIFF through a buffer of the bytes of one strip, which it refuses past a C ``int``
# less 1 (``_decodeStrip``, ``TiffDecode.c``): only a strip or a tile of 2²⁸ numbers of 8 bytes, as a value image of
# the largest size holds, gives more. zlib inflates such Deflate data here, and such LZW or PackBits data is refused,
# as the decoders that read it without libtiff (:func:`_decoded_whole`) would take hours on it.
_PILLOW_MAX_STRIP_BYTES = (1 << 31) - 2
# libtiff reads, of the data of a strip or a tile of more than 1 MiB, at most 10 times the bytes that it gives and 4096
# more (``TIFFFillStrip``, ``TIFFFillTile``, ``tif_read.c``), and refuses data that needs the bytes after them, which
# the browser reads: such a strip or tile is decoded here whole (:func:`_decoded_whole`).
_LIBTIFF_LARGE_DATA, _LIBTIFF_DATA_GROWTH, _LIBTIFF_DATA_MARGIN = 1 << 20, 10, 4096
# The tiles of a TIFF are decompressed a batch at a time, then put in place: a batch gives this many bytes at most, or
# one tile where a tile gives more, so that what libtiff decodes past the edges of the image, and the copies of the
# numbers on the way, stay that size. The strips of a TIFF are decompressed in their place.
_TIFF_BATCH_BYTES = 1 << 24

# The LZW of TIFF, as libtiff decodes it (``LZWDecode``, ``tif_lzw.c``), which the server decodes where libtiff does
# not read the whole data (:func:`_lzw_decoded`): the code that clears the table, the code that ends the data, and the
# first code of a string; codes of 9 bits after each clear, of 12 at most, which address a table of 4096 strings.
# libtiff counts 1024 strings more, which no code reaches, before it refuses a code that adds one (``CSIZE``).
_LZW_CLEAR, _LZW_END, _LZW_FIRST_STRING = 256, 257, 258
_LZW_MIN_BITS, _LZW_MAX_BITS = 9, 12
_LZW_TABLE_SIZE = 1 << _LZW_MAX_BITS
_LZW_LIBTIFF_TABLE_SIZE = _LZW_TABLE_SIZE - 1 + 1024
# What the reader of LZW codes gives at the end of the data.
_LZW_NO_MORE_CODES = -1
# Data of which libtiff reads only a part gives no byte for most of its codes: they clear the table, 9 bits each, and 8
# of them take 9 bytes. The decoder skips a run of them that starts at a byte at once, as many as 64 times 8 at a time,
# so that it reads it as fast as the browser does, and not a code at a time.
_LZW_EIGHT_CLEARS = int(f"{_LZW_CLEAR:09b}" * 8, 2).to_bytes(9, "big")
_LZW_CLEAR_RUNS = re.compile(
    b"(?:" + re.escape(_LZW_EIGHT_CLEARS * 64) + b")*(?:" + re.escape(_LZW_EIGHT_CLEARS) + b")*"
)
# PackBits, as libtiff decodes it (``PackBitsDecode``, ``tif_packbits.c``): a header byte of 0 to 127 copies the 1 to
# 128 bytes after it, one of 129 to 255, -127 to -1 as a signed byte, repeats the byte after it 2 to 128 times, and
# 128, -128, stands for nothing: so do the runs of it, which the decoder skips at once.
_PACKBITS_LAST_LITERAL, _PACKBITS_RUN_BASE = 127, 257
_PACKBITS_NO_OPERATIONS = re.compile(rb"\x80*")

# How to save a value image that the server refuses so that it reads it. A file that is damaged or cut short, or whose
# header does not say what the server reads, is saved again by the writer that made it, whole.
_SAVE_AGAIN = "save it again"
_SAVE_AGAIN_WITH_NUMPY = "save it again with numpy"
_SAVE_ANOTHER_COMPRESSION = "save it without compression, or with LZW, Deflate or PackBits"
_SAVE_WITHOUT_PREDICTOR = "save it without a predictor"
_SAVE_WITH_LZW_OR_DEFLATE = "save it again with LZW or Deflate"
_SAVE_SMALLER_PARTS = "save it in strips of fewer rows, or in smaller tiles"
_SAVE_AS_NUMBERS = "save it as an array of integers or floating-point numbers of 8 to 64 bits"
_SAVE_AS_ROWS_AND_COLUMNS = "save it as an array of rows and columns"

# What Pillow 12 raises on a PNG that the server rebuilds of the IHDR chunk of a value PNG and of its image data, once
# it has checked both (:func:`_read_png`), and that it cannot decode: ``OSError`` for image data that its zlib refuses
# where the server's does not, if any, or ``ValueError``. Such a PNG is refused with a ``ValueError`` that says that it
# is damaged.
_PILLOW_CANNOT_DECODE_PNG = (OSError, ValueError)

# The chunks of a PNG, after its signature: the length and the type of each before its data, its CRC after it. The
# first is the IHDR chunk; the image data is the zlib stream of the IDAT chunks, which follow one another, and the IEND
# chunk ends the file.
_PNG_CHUNK_HEAD = struct.Struct(">I4s")
_PNG_CRC = struct.Struct(">I")
_PNG_IMAGE_DATA, _PNG_END = b"IDAT", b"IEND"
# The IHDR chunk, as libpng reads it: 13 bytes of fields, the width and the height, then the bit depth, the color type,
# the compression method, the filter method and the interlace method, one byte each, then its CRC. PNG has one
# compression method, Deflate (0), one filter method, the five filters of a row (0), and two interlace methods, none
# (0) and Adam7 (1): libpng refuses any other, and so does every reader of value images.
_PNG_IHDR_DATA_BYTES = 13
_PNG_IHDR_FIELDS = struct.Struct(">IIBBBBB")
_PNG_DEFLATE_COMPRESSION, _PNG_ADAPTIVE_FILTERING = 0, 0
_PNG_NO_INTERLACE, _PNG_ADAM7_INTERLACE = 0, 1
# The longest data of a chunk that PNG allows, 2³¹ − 1 bytes: the image data of a PNG rebuilt in memory takes as many
# IDAT chunks as it needs.
_PNG_MAX_CHUNK_DATA = (1 << 31) - 1
# The passes of an interlaced PNG (Adam7), in order: the row and the column of the first pixel of each, and the rows
# and the columns from one of its pixels to the next. Any other PNG stores its pixels in one pass of all its rows.
_ADAM7_PASSES = ((0, 0, 8, 8), (0, 4, 8, 8), (4, 0, 8, 4), (0, 2, 4, 4), (2, 0, 4, 2), (0, 1, 2, 2), (1, 0, 2, 1))
_ONE_PASS = ((0, 0, 1, 1),)
# The byte before each row of a pass, which names the filter of the row: None, Sub, Up, Average or Paeth, from 0 to 4.
# Pillow refuses another, but gives the rows before it, and 0 for the others, where ``ImageFile.LOAD_TRUNCATED_IMAGES``
# is true, as a model package may set it: the server checks the filters itself.
_PNG_FILTER_BYTES = 1
_PNG_LAST_FILTER = 4
# The bytes that the check of the image data of a PNG inflates at a time, and hands zlib at a time, until the last of
# those that the rows need: data that inflates far past them costs no more memory than this.
_PNG_INFLATE_PIECE = 1 << 20
# The window that the check inflates with: zlib's default of 32 KiB, as Pillow inflates and the browser does, whatever
# the header of the stream says. zlib refuses a header that gives a larger one, and does not shrink its window to a
# smaller one, so that it reads data whose distances reach farther back than such a header says.
_ZLIB_WINDOW_BITS = zlib.MAX_WBITS

# The pixels that ``gray_levels`` paints, and ``holds_no_value`` compares, at a time, so that what they
# compute on the way, up to 8 bytes a pixel, stays the size of one chunk and not of the image.
_GRAY_CHUNK = 1 << 20

_RANGE: TypeAdapter[Any] = TypeAdapter(ValueRange)


@dataclass(frozen=True, eq=False)
class TiffLayout:
    """Where the numbers of a TIFF are, and how they are stored, as its tags say: the first value of each.

    Attributes:
        big_endian: Whether the file stores its numbers most significant byte first.
        compression: The Compression tag, 1 (none) by default.
        predictor: The Predictor tag, 1 (none) by default.
        fill_order: The FillOrder tag, 1 by default: with 2, the bits of each byte of compressed data are reversed.
        rows_per_strip: The rows of each strip: RowsPerStrip, all the rows where it is missing, larger, or 0.
        strip_offsets: The StripOffsets tag, ``None`` where it is missing.
        strip_byte_counts: The StripByteCounts tag, ``None`` where it is missing.
        tile_width: The TileWidth tag, ``None`` where it is missing.
        tile_length: The TileLength tag, ``None`` where it is missing.
        tile_offsets: The TileOffsets tag, ``None`` where it is missing: a TIFF that has one stores tiles.
        tile_byte_counts: The TileByteCounts tag, ``None`` where it is missing.
        unreadable: ``None``, or what keeps the browser from reading the header of the file, where the tags that it
            reads say a value image: a tag past its end, too many tags, or no width or height. The probe refuses it.
    """

    big_endian: bool
    compression: int
    predictor: int
    fill_order: int
    rows_per_strip: int
    strip_offsets: np.ndarray | None = field(default=None, repr=False)
    strip_byte_counts: np.ndarray | None = field(default=None, repr=False)
    tile_width: int | None = None
    tile_length: int | None = None
    tile_offsets: np.ndarray | None = field(default=None, repr=False)
    tile_byte_counts: np.ndarray | None = field(default=None, repr=False)
    unreadable: str | None = None


@dataclass(frozen=True, eq=False)
class ValueImageHeader:
    """The type and the size of a value image, as its file gives them.

    Attributes:
        format: ``NPY``, ``PNG`` or ``TIFF``: the name under which the media policy allows the format.
        dtype: The type of the numbers, with the byte order of the file.
        width: The number of columns.
        height: The number of rows.
        tiff: Where the numbers of a TIFF are.
        interlaced: Whether a PNG stores its pixels in the seven passes of Adam7, as its IHDR chunk says.
    """

    format: str
    dtype: np.dtype
    width: int
    height: int
    tiff: TiffLayout | None = field(default=None, repr=False)
    interlaced: bool = False

    @property
    def tile_pixels(self) -> int:
        """The pixels of each tile of a compressed TIFF, which is decoded whole, past the edges of the image too.

        0 for any other image, a TIFF stored without compression included, each of whose tiles the file holds whole,
        and for a tiled TIFF whose tiles do not give their size, which is refused.
        """
        layout = self.tiff
        if layout is None or layout.compression == _TIFF_UNCOMPRESSED or layout.tile_offsets is None:
            return 0
        return max(0, layout.tile_width or 0) * max(0, layout.tile_length or 0)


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
            more than one number per pixel. For a TIFF that is one, as its other tags say, of which
            the browser cannot read the tags, or which does not give its width or its height. The
            message says how to save it.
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
    if header is not None and header.tiff is not None and header.tiff.unreadable is not None:
        # Refused before anything else is checked of it, as the browser refuses it (``readTiffFile``, ``tiff.ts``).
        raise _tiff_refusal(header, header.tiff.unreadable)
    return header


def _probe_npy(stream: IO[bytes]) -> ValueImageHeader:
    fmt = np.lib.format
    try:
        version = fmt.read_magic(stream)
        if version == _NPY_FIRST_VERSION:
            shape, _, dtype = fmt.read_array_header_1_0(stream)
        elif version == _NPY_SECOND_VERSION:
            shape, _, dtype = fmt.read_array_header_2_0(stream)
        elif version == _NPY_UTF8_VERSION:
            shape, _, dtype = _read_npy_utf8_header(stream)
        else:
            raise ValueError(
                f"numpy reads the versions 1.0, 2.0 and 3.0, and it is of version {version[0]}.{version[1]}"
            )
    except _NPY_DAMAGED as exc:
        raise ValueError(_npy_unreadable(exc)) from exc
    if dtype.hasobject:
        raise ValueError(f"The .npy file holds Python objects, which the server does not load: {_SAVE_AS_NUMBERS}.")
    if dtype.kind not in "iuf" or dtype.name not in PIXEL_DTYPES:
        raise ValueError(
            f"The .npy file holds {dtype} numbers. A value image holds integers or floating-point numbers "
            f"of 8 to 64 bits ({', '.join(PIXEL_DTYPES)}): {_SAVE_AS_NUMBERS}."
        )
    rows, columns = _rows_and_columns(tuple(shape))
    return ValueImageHeader(NPY, dtype, width=columns, height=rows)


def _read_npy_utf8_header(stream: IO[bytes]) -> tuple[tuple[int, ...], bool, np.dtype]:
    """Read the header of a ``.npy`` of version 3.0 as numpy reads it (``_read_array_header``).

    Its text is in UTF-8, and numpy measures it in characters; it parses it as it is, without the repair that it makes
    to a header of an older version that Python 2 wrote.

    Raises:
        ValueError: Where numpy refuses it, which it says.
    """
    length_bytes = stream.read(_NPY_UTF8_LENGTH.size)
    if len(length_bytes) < _NPY_UTF8_LENGTH.size:
        raise ValueError("the file ends inside the length of its header")
    (length,) = _NPY_UTF8_LENGTH.unpack(length_bytes)
    raw = stream.read(length)
    if len(raw) < length:
        raise ValueError(f"the file ends inside its header, after {len(raw)} of its {length} bytes")
    text = raw.decode("utf-8")  # a UnicodeDecodeError is a ValueError
    if len(text) > _NPY_MAX_HEADER_SIZE:
        raise ValueError(
            f"its header holds {len(text)} characters, more than the {_NPY_MAX_HEADER_SIZE} that numpy reads"
        )
    try:
        header = ast.literal_eval(text)
    except (SyntaxError, ValueError, TypeError, RecursionError, MemoryError) as exc:
        raise ValueError(f"numpy cannot parse its header: {text!r}") from exc
    if not isinstance(header, dict) or header.keys() != _NPY_HEADER_KEYS:
        raise ValueError(f"its header is not a dictionary of the keys {sorted(_NPY_HEADER_KEYS)}: {text!r}")
    shape, fortran_order = header["shape"], header["fortran_order"]
    if not isinstance(shape, tuple) or not all(isinstance(length, int) for length in shape):
        raise ValueError(f"its shape is not valid: {shape!r}")
    if not isinstance(fortran_order, bool):
        raise ValueError(f"its fortran_order is not a valid bool: {fortran_order!r}")
    try:
        dtype = np.lib.format.descr_to_dtype(header["descr"])
    except TypeError as exc:
        raise ValueError(f"its descr is not a valid dtype descriptor: {header['descr']!r}") from exc
    return shape, fortran_order, dtype


def _npy_unreadable(exc: Exception) -> str:
    """What the refusal of a ``.npy`` that numpy does not read says: why, and how to save it."""
    return f"The server cannot read this .npy file ({str(exc).rstrip('.')}): {_SAVE_AGAIN_WITH_NUMPY}."


def _rows_and_columns(shape: tuple[int, ...]) -> tuple[int, int]:
    """The rows and the columns of an array of one number per pixel, as IO-142 counts them.

    An axis of length 1 does not count, and the rows come before the columns. When a single axis is
    longer than 1, it holds the columns if it is the last axis, and the rows otherwise: (1, 640) is
    one row, (480, 1) and (480, 1, 1) one column, (1, 640, 1) 640 rows of one column. An array of no
    axis longer than 1 is one pixel. This is the rule of Pixano's import, so that the server reads
    the size that the dataset records.
    """
    if 0 in shape:
        raise ValueError(f"The .npy file holds an array of shape {shape}, with no pixel: {_SAVE_AGAIN}.")
    long_axes = [position for position, length in enumerate(shape) if length != 1]
    if len(shape) < 2 or len(long_axes) > 2:
        raise ValueError(
            f"The .npy file holds an array of shape {shape}. A value image holds one number per pixel, in "
            "rows and columns: an array of at least two axes, at most two of them longer than 1, such as "
            f"(rows, columns), (rows, columns, 1) or (1, rows, columns): {_SAVE_AS_ROWS_AND_COLUMNS}."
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
    # The interlace method, after the compression and the filter methods. Of another than none or Adam7, the PNG is
    # refused when it is read (:func:`_check_png_header_chunk`).
    interlaced = len(head) > 28 and head[28] == _PNG_ADAM7_INTERLACE
    dtype = np.dtype(">u2" if depth == 16 else "u1")
    return ValueImageHeader(PNG, dtype, width=width, height=height, interlaced=interlaced)


def _probe_tiff(stream: IO[bytes]) -> ValueImageHeader | None:
    """The header of a TIFF of one channel of a type of numpy, as the browser reads it (``tiffHeader``, ``tiff.ts``).

    Its width, its height and its channels are the first values of their tags, one channel by default. Its type is
    that of the values of BitsPerSample, one bit by default, and of SampleFormat, unsigned by default, when all the
    values of each say the same; a palette has none. Any other TIFF, and one whose tags cannot be read, is an ordinary
    image, which Pillow reads as it reads any.

    A TIFF of one channel of a type of numpy whose first image names more than 4096 tags, one of whose tags lies past
    the end of the file, or one that does not give its width or its height, is a value image that the browser
    refuses: :func:`probe_value_image` refuses it (``TiffLayout.unreadable``). Its missing width or height is 0.
    """
    parsed = _read_tiff_tags(stream)
    if parsed is None:
        return None
    big_endian, tags, unreadable = parsed

    def first(tag: int) -> int | None:
        values = tags.get(tag)
        return None if values is None else int(values[0])

    width, height, channels, photometric = first(_WIDTH), first(_LENGTH), first(_SAMPLES), first(_PHOTOMETRIC)
    bits = np.unique(tags.get(_BITS, np.array([1])))
    formats = np.unique(tags.get(_SAMPLE_FORMAT, np.array([_TIFF_UNSIGNED_FORMAT])))
    kinds = {_TIFF_SAMPLE_KINDS.get(int(value)) for value in formats}
    if (1 if channels is None else channels) != 1 or photometric == _TIFF_PALETTE:
        return None
    if len(bits) != 1 or len(kinds) != 1 or None in kinds:
        return None
    name = f"{kinds.pop()}{int(bits[0])}"
    if name not in PIXEL_DTYPES:
        return None
    if width is None or height is None:
        unreadable = unreadable or "which does not give its width or its height"
        width, height = width or 0, height or 0
    # All the rows where RowsPerStrip is missing, larger than the height, or 0, as the browser reads it.
    rows_per_strip = first(_ROWS_PER_STRIP)
    rows_per_strip = min(height if rows_per_strip is None else rows_per_strip, height) or height
    compression, predictor, fill_order = first(_COMPRESSION), first(_PREDICTOR), first(_FILL_ORDER)
    layout = TiffLayout(
        big_endian=big_endian,
        compression=_TIFF_UNCOMPRESSED if compression is None else compression,
        predictor=_TIFF_NO_PREDICTOR if predictor is None else predictor,
        fill_order=1 if fill_order is None else fill_order,
        rows_per_strip=rows_per_strip,
        strip_offsets=tags.get(_STRIP_OFFSETS),
        strip_byte_counts=tags.get(_STRIP_BYTE_COUNTS),
        tile_width=first(_TILE_WIDTH),
        tile_length=first(_TILE_LENGTH),
        tile_offsets=tags.get(_TILE_OFFSETS),
        tile_byte_counts=tags.get(_TILE_BYTE_COUNTS),
        unreadable=unreadable,
    )
    dtype = np.dtype(name).newbyteorder(">" if big_endian else "<")
    return ValueImageHeader(TIFF, dtype, width=width, height=height, tiff=layout)


def _read_tiff_tags(stream: IO[bytes]) -> tuple[bool, dict[int, np.ndarray], str | None] | None:
    """Read the byte order and the tags of the first image of a TIFF, classic or BigTIFF, as the browser reads them.

    As ``readTiffFile`` (``tiff.ts``): the first entry of a tag that the image names twice or more counts, whatever it
    holds, as libtiff reads it; an entry of no value, or of a field type of no whole number, leaves its tag missing,
    and a later entry never gives it. An entry table cut short gives the entries that it holds.

    Returns:
        Whether the file is big-endian, the values of the tags of :data:`_TIFF_TAGS` that it gives, and why the browser
        refuses the file, if it does, though its tags are read: its first image names more than 4096 tags, or the
        values of one of these tags lie past its end, which leaves the tag missing. ``None`` for a file whose header is
        cut short, whose first image lies past its end, or names no tag: its tags cannot be read.
    """
    size = stream.seek(0, SEEK_END)
    stream.seek(0)
    head = stream.read(16)
    order = {b"II": "<", b"MM": ">"}.get(head[:2])
    if order is None or len(head) < 4:
        return None
    (magic,) = struct.unpack(order + "H", head[2:4])
    if magic == 42:
        pointer_at, count_format, pointer_format, count_dtype = 4, "H", "I", "u4"
    elif magic == 43:
        pointer_at, count_format, pointer_format, count_dtype = 8, "Q", "Q", "u8"
    else:
        return None
    inline = struct.calcsize(pointer_format)
    if size < pointer_at + inline:
        return None
    (offset,) = struct.unpack_from(order + pointer_format, head, pointer_at)
    count_size = struct.calcsize(count_format)
    if offset + count_size > size:
        return None
    stream.seek(offset)
    (count,) = struct.unpack(order + count_format, stream.read(count_size))
    if count == 0:
        return None
    unreadable = None
    if count > _TIFF_MAX_ENTRIES:
        unreadable = f"whose first image names {count} tags, more than the {_TIFF_MAX_ENTRIES} that libtiff reads"
    # Each entry: its tag, its field type, its count of values, then the field of its values or of where they lie.
    entry = np.dtype(
        [("tag", order + "u2"), ("type", order + "u2"), ("count", order + count_dtype), ("value", f"V{inline}")]
    )
    held = min(count, (size - offset - count_size) // entry.itemsize)
    table = np.frombuffer(stream.read(held * entry.itemsize), dtype=entry)
    named, first_entries = np.unique(table["tag"], return_index=True)  # the first entry of each tag
    tags: dict[int, np.ndarray] = {}
    for tag, index in zip(named.tolist(), first_entries.tolist()):
        if tag not in _TIFF_TAGS:
            continue
        field_type, number = int(table["type"][index]), int(table["count"][index])
        field_dtype = _TIFF_FIELD_TYPES.get(field_type)
        if field_dtype is None or number == 0:
            continue
        nbytes = number * int(field_dtype[1])
        value = table["value"][index].tobytes()
        if nbytes <= inline:
            data = value[:nbytes]
        else:
            (pointer,) = struct.unpack(order + pointer_format, value)
            if pointer + nbytes > size:
                unreadable = unreadable or f"whose tag {tag} lies past the end of the file"
                continue
            stream.seek(pointer)
            data = stream.read(nbytes)
        values = np.frombuffer(data, dtype=order + field_dtype)
        if field_dtype == "u8":
            values = np.minimum(values, _INT64_MAX)
        tags[tag] = values.astype(np.int64)
    return order == ">", tags, unreadable


# --- The numbers --------------------------------------------------------------------------------


def read_numbers(stream: IO[bytes], header: ValueImageHeader) -> np.ndarray:
    """Decode the numbers of a value image, as its file holds them.

    They come in the order that the file stores them, whatever the orientation of a TIFF says, and as
    it stores them, a TIFF where 0 is white included. Those of a PNG are those of its first IHDR chunk
    and of its IDAT chunks, whatever its other chunks hold.

    Args:
        stream: The file, seekable.
        header: Its header, from :func:`probe_value_image`.

    Returns:
        An array of its rows and its columns, of the type of the file in the byte order of the machine.

    Raises:
        ValueError: If the file cannot be decoded, such as a TIFF of a compression other than LZW,
            Deflate and PackBits, one damaged or cut short, a PNG whose IHDR chunk libpng refuses, whose data
            stops before the rows that its header says, or a damaged one, whose data breaks or whose Adler-32 is
            wrong: the message then says how to save it.
    """
    stream.seek(0)
    if header.format == NPY:
        try:
            numbers = np.lib.format.read_array(stream, allow_pickle=False)
        except _NPY_DAMAGED as exc:
            raise ValueError(_npy_unreadable(exc)) from exc
    elif header.format == PNG:
        numbers = _read_png(stream, header)
    else:
        numbers = _read_tiff(stream, header)
    numbers = numbers.reshape(header.height, header.width)
    return numbers.astype(numbers.dtype.newbyteorder("="), copy=False)


def _pillow() -> Any:
    """The module ``PIL.Image``, imported here: a base install has no Pillow, and this module must still import."""
    try:
        from PIL import Image
    except ImportError as exc:
        raise ImportError(
            'Decoding an image requires Pillow. Install it with: pip install "pixano-inference[server]"'
        ) from exc
    return Image


# --- PNG ----------------------------------------------------------------------------------------


def _read_png(stream: IO[bytes], header: ValueImageHeader) -> np.ndarray:
    """Decode a value PNG: the numbers of its first IHDR chunk and of its IDAT chunks, as the browser reads them.

    Its IHDR chunk is checked as libpng checks it (:func:`_check_png_header_chunk`), and its image data as zlib reads a
    whole stream given to it in one call, with the filter of each row (:func:`_check_png_image_data`): Pillow checks
    less. It gives as 0 the rows that come after a zlib stream that ends before them, and checks an Adler-32 only
    where it lies in the read that completes the rows, which ends at the end of an IDAT chunk.

    Pillow then decodes a PNG rebuilt in memory, of that IHDR chunk, as the file stores it, and of the image data
    alone. What the other chunks hold changes nothing, as for the browser, where Pillow refuses some, such as a text
    or ICC chunk that inflates past 1 MiB (``MAX_TEXT_CHUNK``, ``PIL/PngImagePlugin.py``), a chunk too short for its
    fields or one before the image data whose CRC is wrong, and decodes the image of a later IHDR chunk. The rebuilt
    PNG is opened without ``Image.open`` and its decompression-bomb check, as the media policy checks its own limit
    on the pixels of the image. Nothing of Pillow's own is changed: the server reads several images at once.
    """
    ihdr, image_data = _png_header_and_image_data(stream)
    _check_png_header_chunk(ihdr, header)
    _check_png_image_data(image_data, header)
    parts = [_PNG_SIGNATURE, ihdr]
    for at in range(0, len(image_data), _PNG_MAX_CHUNK_DATA):
        parts += _png_chunk(_PNG_IMAGE_DATA, image_data[at : at + _PNG_MAX_CHUNK_DATA])
    rebuilt = BytesIO(b"".join(parts + _png_chunk(_PNG_END, b"")))
    del parts, image_data  # copied into ``rebuilt``, which is what Pillow reads
    _pillow()
    from PIL import PngImagePlugin

    numbers: np.ndarray | None = None
    try:
        with PngImagePlugin.PngImageFile(rebuilt) as image:
            numbers = np.asarray(image)
    except _PILLOW_CANNOT_DECODE_PNG as exc:
        raise ValueError(_png_damaged(header)) from exc
    if numbers.shape != (header.height, header.width):
        raise ValueError(f"The server cannot read this PNG file as one channel of numbers: {_SAVE_AGAIN}.")
    return numbers.astype(header.dtype.newbyteorder("="), copy=False)


def _png_header_and_image_data(stream: IO[bytes]) -> tuple[bytes, bytes]:
    """The first chunk of a PNG, its IHDR chunk, as the file stores it, and its image data: its IDAT chunks, joined.

    The IDAT chunks follow one another: the image data ends at the first other chunk after them, as the PNG
    specification says and the browser reads it, or where the file ends, inside an IDAT chunk too. An IEND chunk
    before any IDAT one ends it, empty. No CRC is checked but the IHDR chunk's (:func:`_check_png_header_chunk`), as
    the browser checks no other.

    Each read asks for no more than the file holds: a file object takes the memory of the bytes that a read asks for
    before it reads them, and a chunk may say a length far past the end of the file.
    """
    end = stream.seek(0, SEEK_END)
    stream.seek(len(_PNG_SIGNATURE))
    (length, _) = _PNG_CHUNK_HEAD.unpack(stream.read(_PNG_CHUNK_HEAD.size))
    stream.seek(len(_PNG_SIGNATURE))
    ihdr = stream.read(min(_PNG_CHUNK_HEAD.size + length + _PNG_CRC.size, end - len(_PNG_SIGNATURE)))
    pieces: list[bytes] = []
    found = False
    for name, length in _png_chunks(stream):
        if name == _PNG_IMAGE_DATA:
            found = True
            pieces.append(stream.read(min(length, end - stream.tell())))  # what the file holds of it
        elif found or name == _PNG_END:
            break
    return ihdr, b"".join(pieces)


def _png_chunks(stream: IO[bytes]) -> Iterator[tuple[bytes, int]]:
    """The type and the length of each chunk of a PNG, in order, the stream at the start of its data."""
    at = len(_PNG_SIGNATURE)
    while True:
        stream.seek(at)
        head = stream.read(_PNG_CHUNK_HEAD.size)
        if len(head) < _PNG_CHUNK_HEAD.size:
            return  # the file ends
        length, name = _PNG_CHUNK_HEAD.unpack(head)
        yield name, length
        at += _PNG_CHUNK_HEAD.size + length + _PNG_CRC.size


def _png_chunk(name: bytes, data: bytes) -> list[bytes]:
    """A chunk of a PNG, in three parts: the length of its data and its type, its data, its CRC.

    Joined into a file with the other chunks, its data takes no copy of its own.
    """
    return [_PNG_CHUNK_HEAD.pack(len(data), name), data, _PNG_CRC.pack(zlib.crc32(data, zlib.crc32(name)))]


def _check_png_header_chunk(ihdr: bytes, header: ValueImageHeader) -> None:
    """Refuse a value PNG whose IHDR chunk libpng refuses, whatever Pillow reads (``png_handle_IHDR``, ``pngrutil.c``).

    The chunk must hold 13 bytes, whole in the file, its CRC must be that of its type and its fields, and it must say
    the one compression method and the one filter method of PNG, and one of its two interlace methods. Pillow reads a
    longer chunk, and checks neither the compression method nor, where the IHDR chunk is the last before the image
    data, its CRC.

    Raises:
        ValueError: Which says what is wrong in the chunk, and to save the PNG again.
    """
    length, _ = _PNG_CHUNK_HEAD.unpack_from(ihdr)
    fields_end = _PNG_CHUNK_HEAD.size + _PNG_IHDR_DATA_BYTES
    # Its CRC is that of its type and its fields: the bytes after its length, which takes 4 bytes, as a CRC does.
    checked = ihdr[_PNG_CRC.size : fields_end]
    if length != _PNG_IHDR_DATA_BYTES:
        why = f"holds {length} bytes, where it must hold {_PNG_IHDR_DATA_BYTES}"
    elif len(ihdr) < fields_end + _PNG_CRC.size:
        why = "is cut short by the end of the file"
    elif _PNG_CRC.unpack_from(ihdr, fields_end)[0] != zlib.crc32(checked):
        why = "has a CRC that is not that of its bytes, which are damaged"
    else:
        *_, compression, filtering, interlace = _PNG_IHDR_FIELDS.unpack_from(ihdr, _PNG_CHUNK_HEAD.size)
        if compression != _PNG_DEFLATE_COMPRESSION:
            why = f"says the compression method {compression}, which PNG does not have"
        elif filtering != _PNG_ADAPTIVE_FILTERING:
            why = f"says the filter method {filtering}, which PNG does not have"
        elif interlace not in (_PNG_NO_INTERLACE, _PNG_ADAM7_INTERLACE):
            why = f"says the interlace method {interlace}, which PNG does not have"
        else:
            return
    raise ValueError(
        f"The server cannot read this PNG of {header.dtype.name} numbers, whose IHDR chunk {why}: {_SAVE_AGAIN}."
    )


def _check_png_image_data(image_data: bytes, header: ValueImageHeader) -> None:
    """Refuse the image data of a value PNG as zlib refuses it, given the whole stream in one call.

    Given room for the bytes that the rows of the passes need, each row its filter byte, then its numbers, zlib
    breaks on data that does not decode before it has given them, at the last of them included; after them, it
    reads on only through what gives no byte more, the end of the Deflate blocks, then the Adler-32: it breaks on a
    wrong one, wherever its 4 bytes lie among the IDAT chunks, and on data there that does not decode. It takes data
    that ends before its Adler-32 or inside it, bytes after a right one, and data that gives more bytes than the rows
    need, as it stops at the first byte past them. The filter byte of each row must name one of the five filters of
    PNG, as Pillow and the browser refuse another.

    Raises:
        ValueError: For data that breaks or that names a filter that PNG does not have, which says that the PNG is
            damaged, or that stops before the rows of its header, which says after how many of them; each says to save
            it again.
    """
    sizes = [
        (len(rows), _PNG_FILTER_BYTES + len(columns) * header.dtype.itemsize) for rows, columns in _png_passes(header)
    ]
    needed = sum(count * row_bytes for count, row_bytes in sizes)
    starts = np.cumsum([0] + [count * row_bytes for count, row_bytes in sizes[:-1]])
    filters = np.concatenate(
        [np.zeros(0, dtype=np.int64)]
        + [start + np.arange(count, dtype=np.int64) * row_bytes for start, (count, row_bytes) in zip(starts, sizes)]
    )
    inflated = 0
    try:
        for piece in _png_inflated(image_data, needed):
            first, last = np.searchsorted(filters, [inflated, inflated + len(piece)])
            if (np.frombuffer(piece, dtype=np.uint8)[filters[first:last] - inflated] > _PNG_LAST_FILTER).any():
                raise ValueError(_png_damaged(header))
            inflated += len(piece)
    except zlib.error as exc:
        raise ValueError(_png_damaged(header)) from exc
    if inflated == needed:
        return
    given = 0
    for count, row_bytes in sizes:
        whole = min(count, inflated // row_bytes)
        given += whole
        inflated -= whole * row_bytes
        if whole < count:
            break
    raise ValueError(_png_stops_early(header, given, sum(count for count, _ in sizes)))


def _png_inflated(image_data: bytes, needed: int) -> Iterator[bytes]:
    """The bytes that zlib gives of the ``needed`` ones of the image data of a PNG, read as a whole stream in one call.

    Given a piece at a time, so that they cost no more memory than a piece: zlib keeps what it holds from one piece to
    the next, so that it inflates the stream as in one call. The piece of the last of the bytes needed is inflated
    with all the data left, in one call, so that zlib reads on past them as far as it does in the whole stream.

    Raises:
        zlib.error: Where zlib breaks.
    """
    inflater = zlib.decompressobj(_ZLIB_WINDOW_BITS)
    data = memoryview(image_data)
    at = given = 0  # the first byte of the data that zlib has not taken, and the bytes that it gave
    while given < needed and not inflater.eof:
        if needed - given <= _PNG_INFLATE_PIECE:
            yield inflater.decompress(data[at:], needed - given)
            return
        piece = data[at : at + _PNG_INFLATE_PIECE]
        out = inflater.decompress(piece, _PNG_INFLATE_PIECE)
        taken = len(piece) - len(inflater.unconsumed_tail)
        if not out and not taken:
            return  # the data ends before the bytes needed
        at += taken
        given += len(out)
        yield out


def _png_damaged(header: ValueImageHeader) -> str:
    """What the refusal of a damaged PNG says."""
    return f"The server cannot decode this PNG of {header.dtype.name} numbers, which is damaged: {_SAVE_AGAIN}."


def _png_stops_early(header: ValueImageHeader, given: int, rows: int) -> str:
    """What the refusal of a PNG whose image data gives ``given`` of its ``rows`` whole says."""
    if header.interlaced:
        return (
            f"The server cannot read this interlaced PNG of {header.dtype.name} numbers, whose data stops after "
            f"{given} of the {rows} rows of its passes: {_SAVE_AGAIN}."
        )
    return (
        f"The server cannot read this PNG of {header.dtype.name} numbers, whose data stops after {given} of its "
        f"{rows} rows: {_SAVE_AGAIN}."
    )


def _png_passes(header: ValueImageHeader) -> list[tuple[range, range]]:
    """The rows and the columns of the image that each pass of a PNG holds, in order, for the passes that hold pixels.

    A pass that holds none, as some of Adam7 in an image narrower or lower than 8 pixels, takes no byte of the data.
    """
    passes = _ADAM7_PASSES if header.interlaced else _ONE_PASS
    held = [(range(top, header.height, down), range(left, header.width, across)) for top, left, down, across in passes]
    return [(rows, columns) for rows, columns in held if rows and columns]


# --- TIFF ---------------------------------------------------------------------------------------


@dataclass(frozen=True, eq=False)
class _TiffParts:
    """The strips or the tiles of a TIFF, as many as its image needs, and the bytes of each that the file holds.

    Attributes:
        kind: ``strip`` or ``tile``, as a message names one.
        offsets: Where the data of each starts in the file.
        held: The bytes of its data that its byte count gives, cut at the end of the file.
        counts: The bytes that its byte count gives; those of its rows where a TIFF stored without compression gives
            none, as libtiff estimates them.
        sizes: The bytes of the numbers that each gives: a strip, its rows of the image; a tile, the whole tile.
        rows: The rows of a whole strip or tile: RowsPerStrip, or TileLength.
        columns: Its columns: the width of the image, or TileWidth.
        across: The strips or tiles in a row of the image: 1 strip, or the tiles across.
    """

    kind: str
    offsets: np.ndarray
    held: np.ndarray
    counts: np.ndarray
    sizes: np.ndarray
    rows: int
    columns: int
    across: int

    def place(self, index: int) -> tuple[int, int]:
        """The row and the column of the image where the first number of a strip or a tile goes."""
        return (index // self.across) * self.rows, (index % self.across) * self.columns


def _read_tiff(stream: IO[bytes], header: ValueImageHeader) -> np.ndarray:
    """Decode the numbers of a value TIFF from its strips or its tiles, as every reader of value images decodes them.

    Stored without compression, the bytes of each strip or tile are its numbers, whatever its Predictor and its
    FillOrder say, as the browser reads them. Compressed with LZW, Deflate or PackBits, its strips or tiles are
    decompressed through libtiff (:func:`_decompress`), their bits reversed first where the FillOrder is 2; the
    predictor of LZW and Deflate is then undone here (:func:`_numbers_of_rows`), horizontal differencing, or the
    floating-point predictor of floating-point numbers. Any other compression is refused, and so is a TIFF that does
    not say where its strips or its tiles lie, or one of which does not give the bytes of its rows.
    """
    layout = header.tiff
    assert layout is not None and layout.unreadable is None  # :func:`probe_value_image` refuses it
    dtype = header.dtype
    codec = None
    predictor = _TIFF_NO_PREDICTOR
    if layout.compression != _TIFF_UNCOMPRESSED:
        codec = _TIFF_CODECS.get(layout.compression)
        if codec is None:
            name = _TIFF_COMPRESSION_NAMES.get(layout.compression)
            compressed = (
                f"with the compression {layout.compression}"
                if name is None
                else (f"with {name} (compression {layout.compression})")
            )
            raise _tiff_refusal(header, f"which is compressed {compressed}", _SAVE_ANOTHER_COMPRESSION)
        predictor = layout.predictor if codec.takes_predictor else _TIFF_NO_PREDICTOR
        if predictor not in (_TIFF_NO_PREDICTOR, _TIFF_HORIZONTAL_PREDICTOR) and not (
            predictor == _TIFF_FLOATING_POINT_PREDICTOR and dtype.kind == "f"
        ):
            raise ValueError(
                f"The server cannot read this TIFF of {dtype.name} numbers, stored with the predictor {predictor}, "
                f"which it does not undo on them: {_SAVE_WITHOUT_PREDICTOR}."
            )
    size = stream.seek(0, SEEK_END)
    parts = _tiff_parts(header, size, compressed=codec is not None)
    _check_held(parts, header, codec)
    if codec is None:
        return _read_uncompressed(stream, header, parts)
    return _read_compressed(stream, header, parts, codec, predictor)


def _tiff_refusal(header: ValueImageHeader, why: str, advice: str = _SAVE_AGAIN) -> ValueError:
    """The refusal of a value TIFF: what is wrong with it, and how to save it."""
    return ValueError(f"The server cannot read this TIFF of {header.dtype.name} numbers, {why}: {advice}.")


def _tiff_parts(header: ValueImageHeader, size: int, compressed: bool) -> _TiffParts:
    """The strips or the tiles of a TIFF that its image needs, from their offsets, their byte counts and their size.

    A TIFF of numbers stored without compression may leave out the byte counts: each strip or tile then holds the
    bytes of its rows. A compressed one must give them, as nothing else says where its data ends.

    Raises:
        ValueError: For a TIFF that does not say where its strips or its tiles lie, or the size of its tiles, or that
            gives fewer than its image needs.
    """
    layout = header.tiff
    assert layout is not None
    width, height, itemsize = header.width, header.height, header.dtype.itemsize
    tiled = layout.tile_offsets is not None
    kind = "tile" if tiled else "strip"
    offsets = layout.tile_offsets if tiled else layout.strip_offsets
    counts = layout.tile_byte_counts if tiled else layout.strip_byte_counts
    rows = (layout.tile_length or 0) if tiled else layout.rows_per_strip
    columns = (layout.tile_width or 0) if tiled else width
    sizeless = tiled and not (rows > 0 and columns > 0)
    if compressed and (offsets is None or counts is None or sizeless):
        why = (
            "whose compressed tiles do not say their size and what they hold"
            if tiled
            else "whose compressed strips do not say where they lie and what they hold"
        )
        raise _tiff_refusal(header, why)
    if offsets is None:
        raise _tiff_refusal(header, "which does not say where its strips or its tiles lie")
    if sizeless:
        raise _tiff_refusal(header, "whose tiles do not give their size")
    if rows <= 0:
        raise _tiff_refusal(header, f"whose strips hold {rows} rows each")
    across = -(-width // columns)
    needed = across * -(-height // rows)
    given = min(len(offsets), len(offsets) if counts is None else len(counts))
    if given < needed:
        raise _tiff_refusal(header, f"with {given} {kind}s, where it needs {needed}")
    # A strip is as wide as the image, and the last one ends with it; a tile is whole, past its edges too.
    whole = rows * columns * itemsize
    if whole > _INT64_MAX // 2:
        raise _tiff_refusal(header, f"whose {kind}s of {rows} rows of {columns} numbers are larger than any file")
    if tiled:
        sizes = np.full(needed, whole, dtype=np.int64)
    else:
        tops = np.arange(needed, dtype=np.int64) * rows
        sizes = np.minimum(rows, height - tops) * (columns * itemsize)
    offsets = offsets[:needed]
    counts = sizes if counts is None else counts[:needed]
    if (offsets < 0).any() or (counts < 0).any():
        at = int(np.flatnonzero((offsets < 0) | (counts < 0))[0])
        # Of a field type of signed numbers, which libtiff refuses.
        raise _tiff_refusal(header, f"whose {kind} {at} lies at byte {offsets[at]}, of {counts[at]} bytes")
    held = np.clip(np.minimum(counts, size - np.minimum(offsets, size)), 0, None)
    return _TiffParts(kind, offsets, held, counts, sizes, rows, columns, across)


def _check_held(parts: _TiffParts, header: ValueImageHeader, codec: _TiffCodec | None) -> None:
    """Refuse a TIFF of which a strip or a tile cannot give the bytes of its numbers, before anything is allocated.

    Each holds the bytes that its byte count gives, cut at the end of the file: stored without compression, they must
    be as many as those of its numbers; compressed, as many as can give them, each byte giving ``max_expansion`` at
    most. A file that ends inside a strip or a tile, cut short or with a byte count past its end, gives its numbers
    when the bytes that it holds give them.

    Raises:
        ValueError: Which says which strip or tile, the bytes that it holds and those that its numbers need.
    """
    expansion = 1 if codec is None else codec.max_expansion
    short = np.flatnonzero(parts.held * expansion < parts.sizes)
    if not len(short):
        return
    at = int(short[0])
    offset, held, count, needed = (
        int(values[at]) for values in (parts.offsets, parts.held, parts.counts, parts.sizes)
    )
    holds = f"{held} bytes" if held == count else f"{held} of the {count} bytes that its byte count gives"
    if codec is None:
        why = f"whose {parts.kind} at byte {offset} holds {holds}, where its numbers need {needed}"
    else:
        why = (
            f"whose {codec.name} {parts.kind} at byte {offset} holds {holds}, which cannot give the {needed} bytes of "
            "its numbers"
        )
    raise _tiff_refusal(header, why)


def _read_uncompressed(stream: IO[bytes], header: ValueImageHeader, parts: _TiffParts) -> np.ndarray:
    """The numbers of a TIFF stored without compression, in its byte order: the first bytes of each strip or tile.

    A strip is read into its rows of the image; a tile into a tile, of which the part that lies in the image is
    copied to its place.
    """
    width, height, dtype = header.width, header.height, header.dtype
    numbers = np.empty((height, width), dtype=dtype)
    if parts.kind == "strip":
        rows_of_bytes = numbers.view(np.uint8).reshape(height, width * dtype.itemsize)
        for index, offset in enumerate(parts.offsets.tolist()):
            top, _ = parts.place(index)
            _read_into(stream, offset, rows_of_bytes[top : top + parts.rows])
        return numbers
    tile = np.empty((parts.rows, parts.columns), dtype=dtype)
    for index, offset in enumerate(parts.offsets.tolist()):
        _read_into(stream, offset, tile)
        top, left = parts.place(index)
        rows, columns = min(parts.rows, height - top), min(parts.columns, width - left)
        numbers[top : top + rows, left : left + columns] = tile[:rows, :columns]
    return numbers


def _read_into(stream: IO[bytes], offset: int, target: np.ndarray) -> None:
    """Fill an array with the bytes of the file from ``offset``, which :func:`_check_held` found that it holds.

    Read as bytes: a memoryview of numbers in the byte order other than the machine's casts to no other format.
    """
    view = memoryview(target.reshape(-1).view(np.uint8))
    stream.seek(offset)
    filled = 0
    while filled < len(view):
        read = stream.readinto(view[filled:])  # type: ignore[attr-defined]
        if not read:
            raise ValueError(f"The TIFF file ends before the bytes of its strips or its tiles: {_SAVE_AGAIN}.")
        filled += read


def _read_compressed(
    stream: IO[bytes], header: ValueImageHeader, parts: _TiffParts, codec: _TiffCodec, predictor: int
) -> np.ndarray:
    """The numbers of a compressed TIFF, in the byte order of the machine.

    Its strips are decompressed in their place in the image, its tiles a batch at a time, then put in place: each
    through a copy made for libtiff (:func:`_decompress`), but for a strip or a tile of which libtiff does not read
    the whole data, which is decoded whole (:func:`_decoded_whole`). Their predictor is then undone
    (:func:`_numbers_of_rows`).
    """
    layout = header.tiff
    assert layout is not None
    width, height, dtype = header.width, header.height, header.dtype
    row_bytes = parts.columns * dtype.itemsize
    if parts.rows * row_bytes > _PILLOW_MAX_STRIP_BYTES and codec is not _DEFLATE:
        raise _tiff_refusal(
            header,
            f"whose {codec.name} {parts.kind}s give {parts.rows * row_bytes} bytes each, more than libtiff decodes "
            "under Pillow",
            _SAVE_SMALLER_PARTS,
        )
    data = memoryview(_file_bytes(stream))
    if layout.compression == _TIFF_LZW:
        _refuse_old_lzw(data, parts, header)
    whole = _read_whole(parts, row_bytes)
    if parts.kind == "strip":
        decoded = np.empty((height, row_bytes), dtype=np.uint8)
        for start, stop in _batches(whole, len(whole)):
            target = decoded[start * parts.rows : stop * parts.rows]
            if whole[start]:
                _decoded_whole(data, parts, start, target, header, codec)
            else:
                _decompress(data, parts, start, stop, target, header, codec)
        return _numbers_of_rows(decoded, parts.columns, dtype, predictor)
    numbers = np.empty((height, width), dtype=dtype.newbyteorder("="))
    for start, stop in _batches(whole, max(1, _TIFF_BATCH_BYTES // (parts.rows * row_bytes))):
        decoded = np.empty(((stop - start) * parts.rows, row_bytes), dtype=np.uint8)
        if whole[start]:
            _decoded_whole(data, parts, start, decoded, header, codec)
        else:
            _decompress(data, parts, start, stop, decoded, header, codec)
        tiles = _numbers_of_rows(decoded, parts.columns, dtype, predictor).reshape(-1, parts.rows, parts.columns)
        for index, tile in enumerate(tiles, start):
            top, left = parts.place(index)
            rows, columns = min(parts.rows, height - top), min(parts.columns, width - left)
            numbers[top : top + rows, left : left + columns] = tile[:rows, :columns]
    return numbers


def _file_bytes(stream: IO[bytes]) -> bytes:
    """The bytes of a file: those of a ``BytesIO`` without a copy, where it shares them."""
    getvalue = getattr(stream, "getvalue", None)
    if getvalue is not None:
        return getvalue()
    stream.seek(0)
    return stream.read()


def _refuse_old_lzw(data: memoryview, parts: _TiffParts, header: ValueImageHeader) -> None:
    """Refuse the LZW data of the first TIFFs, which libtiff would decode (``_OLD_LZW_FIRST_BYTE``).

    libtiff tells it by the first two bytes of the data of a strip or a tile that holds two at least, their bits
    reversed first for fill order 2, and so does the browser.
    """
    layout = header.tiff
    assert layout is not None
    starts = parts.offsets[parts.held >= 2]
    file_bytes = np.frombuffer(data, dtype=np.uint8)
    first, second = file_bytes[starts], file_bytes[starts + 1]
    if layout.fill_order == _TIFF_REVERSED_FILL_ORDER:
        first, second = _REVERSED_BITS[first], _REVERSED_BITS[second]
    old = np.flatnonzero((first == _OLD_LZW_FIRST_BYTE) & (second % 2 == 1))
    if len(old):
        raise _tiff_refusal(
            header,
            f"whose LZW {parts.kind} at byte {int(starts[old[0]])} holds the codes of the LZW of the TIFFs before "
            "TIFF 5.0",
            _SAVE_WITH_LZW_OR_DEFLATE,
        )


def _read_whole(parts: _TiffParts, row_bytes: int) -> np.ndarray:
    """Which strips or tiles libtiff would not read whole, decoded whole here (:func:`_decoded_whole`).

    Those of data of more than 1 MiB that holds more than 10 times the bytes that they give, and 4096 more
    (``_LIBTIFF_LARGE_DATA``), counting the bytes of the rows of the image that a strip gives, whose libtiff counts
    those of a whole strip: libtiff reads the whole data of any other. Every one, where each gives more bytes than
    Pillow decodes (``_PILLOW_MAX_STRIP_BYTES``).
    """
    if parts.rows * row_bytes > _PILLOW_MAX_STRIP_BYTES:
        return np.ones(len(parts.held), dtype=bool)
    beyond = (parts.held - _LIBTIFF_DATA_MARGIN) // _LIBTIFF_DATA_GROWTH > parts.sizes
    return (parts.held > _LIBTIFF_LARGE_DATA) & beyond


def _batches(whole: np.ndarray, limit: int) -> Iterator[tuple[int, int]]:
    """The strips or the tiles decoded together, as ranges of their indices.

    Up to ``limit`` of them that follow one another, and each of those that are decoded whole (``whole``) alone.
    """
    start = 0
    for alone in [*np.flatnonzero(whole).tolist(), len(whole)]:
        for first in range(start, alone, limit):
            yield first, min(first + limit, alone)
        if alone < len(whole):
            yield alone, alone + 1
        start = alone + 1


def _decompress(
    data: memoryview,
    parts: _TiffParts,
    start: int,
    stop: int,
    target: np.ndarray,
    header: ValueImageHeader,
    codec: _TiffCodec,
    counts: np.ndarray | None = None,
) -> None:
    """Decompress the strips or the tiles from ``start`` to ``stop`` through libtiff, by Pillow, into ``target``.

    Pillow decodes a copy of them made in memory (:func:`_tiff_copy`), as strips of the rows of one, into ``target``,
    their rows of bytes one after the other: given the image to decode into, it runs no decompression-bomb check of
    its own (``load_prepare``, ``PIL/TiffImagePlugin.py``), whatever ``Image.MAX_IMAGE_PIXELS`` says, and nothing of
    Pillow's own is changed. It refuses any strip that libtiff cannot decode, whatever
    ``ImageFile.LOAD_TRUNCATED_IMAGES`` says (``_load_libtiff``).

    Args:
        data: The bytes of the file.
        parts: The strips or the tiles of the image.
        start: The first one to decompress.
        stop: The one after the last.
        target: Their rows of bytes, filled here.
        header: The header of the image.
        codec: Its compression.
        counts: The bytes of the data of each that libtiff reads: all those that it holds by default.

    Raises:
        ValueError: For data that libtiff cannot decode: it breaks, it stops before the bytes of the numbers, or its
            Adler-32 is wrong.
    """
    image_module = _pillow()
    from PIL import TiffImagePlugin

    layout = header.tiff
    assert layout is not None
    rows, row_bytes = target.shape
    held = parts.held[start:stop] if counts is None else counts
    copy = _tiff_copy(
        data, parts.offsets[start:stop], held, row_bytes, rows, parts.rows, layout.compression, layout.fill_order
    )
    with TiffImagePlugin.TiffImageFile(BytesIO(copy)) as image:
        image.im = image_module.frombuffer("L", (row_bytes, rows), target, "raw", "L", 0, 1).im
        try:
            image.load()
        except OSError as exc:
            raise _tiff_refusal(header, f"whose {codec.name} data is damaged or cut short") from exc


def _tiff_copy(
    data: memoryview,
    offsets: np.ndarray,
    counts: np.ndarray,
    row_bytes: int,
    rows: int,
    rows_per_strip: int,
    compression: int,
    fill_order: int,
) -> bytes:
    """A TIFF made in memory of strips or tiles of a compressed TIFF, for libtiff to decompress.

    It holds what libtiff needs to decompress them and nothing else: their data, ``counts[i]`` bytes from
    ``offsets[i]`` in the file, the compression and the fill order of the file. Its layout says strips of
    ``rows_per_strip`` rows of 8-bit unsigned samples of one channel where 0 is black, ``row_bytes`` of them in each
    row, without predictor or orientation, so that no mode of Pillow limits the types of the numbers, and so that
    libtiff gives the bytes of their data as it decodes them. A tile is a strip of the rows of the tile.

    The data of the strips or tiles is copied one after the other, or as the one part of the file that holds them all,
    where it is smaller, as when they share their data: the copy is never larger than the file.
    """
    first, last = int(offsets.min()), int((offsets + counts).max())
    if last - first <= int(counts.sum()):
        blocks = [data[first:last]]
        starts = offsets - first
    else:
        blocks = [data[offset : offset + count] for offset, count in zip(offsets.tolist(), counts.tolist())]
        starts = np.cumsum(counts) - counts
    data_size = sum(len(block) for block in blocks)
    fill = _TIFF_REVERSED_FILL_ORDER if fill_order == _TIFF_REVERSED_FILL_ORDER else 1
    entries: list[tuple[int, int, Sequence[int] | None]] = [
        (_WIDTH, _LONG, [row_bytes]),
        (_LENGTH, _LONG, [rows]),
        (_BITS, _SHORT, [_COPY_BITS]),
        (_COMPRESSION, _SHORT, [compression]),
        (_PHOTOMETRIC, _SHORT, [_COPY_BLACK_IS_ZERO]),
        (_FILL_ORDER, _SHORT, [fill]),
        (_STRIP_OFFSETS, _LONG, None),
        (_SAMPLES, _SHORT, [_COPY_ONE_CHANNEL]),
        (_ROWS_PER_STRIP, _LONG, [rows_per_strip]),
        (_STRIP_BYTE_COUNTS, _LONG, None),
    ]
    arrays = len(offsets)
    for big in (False, True):
        # The header, then the entries of the image and where the next one lies, then the offsets and the byte counts
        # where they do not fit in their entries, then the data.
        head_size, count_format, entry_format, pointer_format, array_type = (
            (16, "<Q", "<HHQ", "<Q", _LONG8) if big else (8, "<H", "<HHI", "<I", _LONG)
        )
        inline = struct.calcsize(pointer_format)
        entry_size = struct.calcsize(entry_format) + inline
        ifd_size = struct.calcsize(count_format) + len(entries) * entry_size + inline
        array_bytes = arrays * inline
        data_at = head_size + ifd_size + (2 * array_bytes if array_bytes > inline else 0)
        if big or data_at + data_size <= _CLASSIC_TIFF_MAX_SIZE:
            break
    array_values = {_STRIP_OFFSETS: (data_at + starts).tolist(), _STRIP_BYTE_COUNTS: counts.tolist()}
    packed: list[bytes] = []
    extra: list[bytes] = []  # the values that do not fit in their entries
    for tag, field_type, values in entries:
        if values is None:
            field_type, values = array_type, array_values[tag]
        raw = struct.pack(
            f"<{len(values)}{'Q' if field_type == _LONG8 else 'I' if field_type == _LONG else 'H'}", *values
        )
        if len(raw) <= inline:
            value = raw.ljust(inline, b"\0")
        else:
            value = struct.pack(pointer_format, head_size + ifd_size + sum(len(part) for part in extra))
            extra.append(raw)
        packed.append(struct.pack(entry_format, tag, field_type, len(values)) + value)
    if big:
        head = b"II" + struct.pack("<HHHQ", 43, 8, 0, head_size)
    else:
        head = b"II" + struct.pack("<HI", 42, head_size)
    ifd = struct.pack(count_format, len(entries)) + b"".join(packed) + struct.pack(pointer_format, 0)
    return b"".join([head, ifd, *extra, *blocks])


def _decoded_whole(
    data: memoryview, parts: _TiffParts, index: int, target: np.ndarray, header: ValueImageHeader, codec: _TiffCodec
) -> None:
    """Decode the whole data of a strip or a tile into ``target``, where libtiff would read only its first bytes.

    libtiff reads, of the data of a strip or a tile of more than 1 MiB, only 10 times the bytes that it gives and 4096
    more (``_LIBTIFF_LARGE_DATA``), where the browser reads it whole. zlib inflates Deflate data here, as libtiff has
    it inflate data, in one call that asks for the bytes of its rows: it reads on past them only through the end of
    the Deflate blocks, then the Adler-32, as it reads the image data of a PNG (:func:`_png_inflated`). LZW and
    PackBits data gives its bytes before any byte after them: libtiff decodes the first bytes that it reads, which give
    them all where they hold them, and the data is decoded whole as the browser decodes it where libtiff refuses them
    (:func:`_lzw_decoded`, :func:`_unpacked`).

    Raises:
        ValueError: For data that breaks or that stops before the bytes of the numbers.
    """
    layout = header.tiff
    assert layout is not None
    offset, held, needed = int(parts.offsets[index]), int(parts.held[index]), target.size
    if codec is not _DEFLATE:
        read = min(held, _LIBTIFF_DATA_GROWTH * needed + _LIBTIFF_DATA_MARGIN)  # all that libtiff reads of it
        try:
            _decompress(data, parts, index, index + 1, target, header, codec, np.array([read], dtype=np.int64))
            return
        except ValueError:
            pass  # libtiff refuses the bytes that it reads: the whole data says whether it gives the numbers
    piece = bytes(data[offset : offset + held])
    if layout.fill_order == _TIFF_REVERSED_FILL_ORDER:
        piece = piece.translate(_REVERSED_BYTES)
    where = f"{codec.name} {parts.kind} at byte {offset}"
    try:
        if codec is _DEFLATE:
            decoded = zlib.decompressobj(_ZLIB_WINDOW_BITS).decompress(piece, needed)
        elif layout.compression == _TIFF_LZW:
            decoded = _lzw_decoded(piece, needed)
        else:
            decoded = _unpacked(piece, needed)
    except (zlib.error, ValueError) as exc:
        raise _tiff_refusal(header, f"whose {where} is damaged ({exc})") from exc
    if len(decoded) < needed:
        raise _tiff_refusal(header, f"whose {where} gives {len(decoded)} bytes, where its numbers need {needed}")
    target.reshape(-1)[:] = np.frombuffer(decoded, dtype=np.uint8)


def _lzw_decoded(data: bytes, needed: int) -> bytes:
    """Decode LZW data as libtiff writes it and reads it, and as the browser does (``decodeLzw``).

    Codes of 9 to 12 bits, the most significant bit first, each one bit longer once the table holds one string less
    than the largest code of their length. The data starts by clearing its table, and ends with the end code, or with
    the bytes that it must give: the decoder stops once it has them, in the middle of a string too.

    Returns:
        The bytes that the data gives, ``needed`` at most: fewer where it ends before.

    Raises:
        ValueError: For data that does not start by clearing its table, or that uses a code not yet in its table or
            past its full table.
    """
    output = bytearray(needed)
    # Of each string of the table, where the output holds it, and its length.
    starts, lengths = [0] * _LZW_TABLE_SIZE, [0] * _LZW_TABLE_SIZE
    next_code, bits = _LZW_FIRST_STRING, _LZW_MIN_BITS
    read = buffer = buffered = 0

    def read_code() -> int:
        nonlocal read, buffer, buffered
        while buffered < bits:
            if read == len(data):
                return _LZW_NO_MORE_CODES
            buffer = (buffer << 8) | data[read]
            read += 1
            buffered += 8
        buffered -= bits
        code = buffer >> buffered
        buffer &= (1 << buffered) - 1
        return code

    given = 0
    # The string of the code before, where the output holds it; none until the data clears its table.
    previous_start = previous_length = 0
    while given < needed:
        code = read_code()
        if code == _LZW_CLEAR:
            next_code, bits = _LZW_FIRST_STRING, _LZW_MIN_BITS
            while code == _LZW_CLEAR:
                if buffered == 0:  # the next code starts at a byte: the clear codes from it are skipped at once
                    clears = _LZW_CLEAR_RUNS.match(data, read)
                    assert clears is not None  # it matches no byte too
                    read = clears.end()
                code = read_code()
            if code in (_LZW_NO_MORE_CODES, _LZW_END):
                break
            if code > _LZW_END:  # after a clear, the table holds bytes only
                raise ValueError(f"it uses the code {code} after a clear")
            previous_start, previous_length = given, 1
            output[given] = code
            given += 1
            continue
        if code in (_LZW_NO_MORE_CODES, _LZW_END):
            break
        if previous_length == 0:
            raise ValueError(f"it starts with the code {code}, where it must clear its table")
        if code > next_code:
            raise ValueError(f"it uses the code {code}, not yet in its table")
        if next_code == _LZW_LIBTIFF_TABLE_SIZE:
            raise ValueError(f"it uses the code {code} past its full table, which it must clear")
        # The new string is the previous one and the first byte of this one. Past the table, libtiff counts the
        # strings that no code reaches.
        if next_code < _LZW_TABLE_SIZE:
            starts[next_code], lengths[next_code] = previous_start, previous_length + 1
        next_code += 1
        if next_code == (1 << bits) - 1 and bits < _LZW_MAX_BITS:
            bits += 1
        start = given
        if code < _LZW_CLEAR:
            output[given] = code
            given += 1
        else:
            # The string of the code just added ends with its own first byte, which the copy writes first: it is
            # copied a part at a time, each from bytes that the copy has written. A string longer than the bytes left
            # gives its first bytes.
            end, source = min(given + lengths[code], needed), starts[code]
            while given < end:
                count = min(end - given, given - source)
                output[given : given + count] = output[source : source + count]
                given, source = given + count, source + count
        previous_start, previous_length = start, given - start
    return bytes(output[:given])


def _unpacked(data: bytes, needed: int) -> bytes:
    """Decode PackBits data as libtiff and the browser decode it (``unpackBits``, ``tiffCompression.ts``).

    The decoder stops once it has the bytes that the data must give, in the middle of a run too, and a run that the
    data cuts short gives none of its bytes.

    Returns:
        The bytes that the data gives, ``needed`` at most: fewer where it ends before.
    """
    output = bytearray(needed)
    read = given = 0
    while given < needed:
        no_operations = _PACKBITS_NO_OPERATIONS.match(data, read)
        assert no_operations is not None  # it matches no byte too
        read = no_operations.end()
        if read == len(data):
            break
        header = data[read]
        read += 1
        if header > _PACKBITS_LAST_LITERAL:  # a byte repeated
            count = min(_PACKBITS_RUN_BASE - header, needed - given)
            if read == len(data):
                break
            output[given : given + count] = data[read : read + 1] * count
            read += 1
        else:  # bytes copied
            count = min(header + 1, needed - given)
            if read + count > len(data):
                break
            output[given : given + count] = data[read : read + count]
            read += count
        given += count
    return bytes(output[:given])


def _numbers_of_rows(decoded: np.ndarray, columns: int, dtype: np.dtype, predictor: int) -> np.ndarray:
    """The numbers of rows of bytes that libtiff decoded, their predictor undone, in the byte order of the machine.

    Horizontal differencing (the predictor 2) wrote each number of a row less the one before it, as a whole number of
    its size, a floating-point number by its bits, in the byte order of the file (``horAcc16``, ``tif_predict.c``). The
    floating-point predictor (the predictor 3) wrote a row as the most significant byte of each of its numbers, then
    the next byte of each, and so on, each byte less the byte before it, whatever the byte order of the file
    (``fpAcc``). A row of a tile is a row of the tile.

    Args:
        decoded: Rows of bytes, of ``columns`` numbers each; changed in place.
        columns: The numbers of each row.
        dtype: Their type, in the byte order of the file.
        predictor: 1, 2, or 3 for floating-point numbers.
    """
    native = dtype.newbyteorder("=")
    rows = decoded.shape[0]
    if predictor == _TIFF_FLOATING_POINT_PREDICTOR:
        np.cumsum(decoded, axis=1, dtype=np.uint8, out=decoded)
        planes = decoded.reshape(rows, dtype.itemsize, columns)  # the most significant byte of each number first
        if np.little_endian:
            planes = planes[:, ::-1]  # the least significant one first, as the machine holds a number
        return np.ascontiguousarray(planes.transpose(0, 2, 1)).view(native).reshape(rows, columns)
    numbers = decoded.view(dtype).reshape(rows, columns)
    if not dtype.isnative:
        numbers = numbers.byteswap(inplace=True).view(native)
    if predictor == _TIFF_HORIZONTAL_PREDICTOR:
        unsigned = numbers.view(f"u{dtype.itemsize}")
        np.cumsum(unsigned, axis=1, dtype=unsigned.dtype, out=unsigned)
    return numbers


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
