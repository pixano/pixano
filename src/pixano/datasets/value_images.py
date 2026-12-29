# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The files of value images: what their header says, their pixels, and which images are value images.

A value image holds one number per pixel, to read rather than to show as it is: a `.npy` array, or a
PNG or a TIFF of one channel whose numbers are whole numbers of more than 8 bits or floating-point
numbers. A gray PNG or TIFF of 8 bits is one too in a view that declares that type (DATA-59, DATA-62).
The import, the small pictures and the Python API read these files here:

- `read_header` reads the format, the size, the channels and the type of an image file from its
  header, without its pixels: a `.npy` with `numpy.lib.format`, a TIFF from its tags, a PNG from its
  header, a file of another format with Pillow.
- `ImageHeader.is_value_image` says whether an image is a value image in a view, and
  `ImageHeader.undecodable` what keeps its pixels from being decoded, as far as its header says.
- `with_data_checked` says too what the data of a value image keeps from being decoded: of a PNG,
  image data that zlib, given it whole, refuses before it has the rows that its header says, or
  right after them, which it inflates without keeping it; of a TIFF, LZW data that no reader reads.
- `decode` reads the pixels of a value image into an array of the type and the size of its file: of
  a PNG, the numbers of its IHDR chunk and its image data, whatever its other chunks hold; of a TIFF,
  those of its strips or its tiles, whatever its orientation.

Every reader of value images, the browser's, this module's and the model server's, reads their header
alike, and the browser's reading is the one that counts (`ui/apps/pixano/src/lib/valueImages`): libraries
only decompress. Each refusal names the file, says why, and how to save it.

A `.npy` that does not hold one real number per pixel is refused (IO-142), and an array of Python
objects is never loaded. An array that reads well and is not an image raises `NotAnImageError`; a file
that cannot be read, or that is cut short, raises a plain `ImageFileError`.
"""

from __future__ import annotations

import importlib
import io
import itertools
import math
import re
import struct
import tokenize
import zlib
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, NamedTuple

import numpy as np
import numpy.lib.format as npy_format

from .pixel_values import PIXEL_DTYPES


#: The suffixes of the files that hold arrays: a `.npy`, and a TIFF under either of its extensions.
#: An import takes them as images (IO-141), and leaves out those that share a folder with images of
#: another format (IO-143).
ARRAY_SUFFIXES = frozenset({".npy", ".tif", ".tiff"})

#: The suffixes of the files that may hold a value image: an array, or a PNG.
VALUE_IMAGE_SUFFIXES = ARRAY_SUFFIXES | {".png"}

#: The first bytes of a `.npy` file.
NPY_MAGIC = b"\x93NUMPY"

# How a `.npy` writes the length of its header, after its magic and its version, by version: each version that
# numpy writes. Version 3.0 is version 2.0 whose header is UTF-8 rather than Latin-1, which numpy writes for the
# names of the fields of a record that Latin-1 does not hold; it may hold an array of numbers too.
_NPY_HEADER_LENGTHS = {(1, 0): "<H", (2, 0): "<I", (3, 0): "<I"}
# The longest header that numpy reads (its `max_header_size`), and that this module reads.
_NPY_MAX_HEADER_LENGTH = 10000

#: The most pixels of a value image that is decoded, as the browser shows one (`MAX_VALUE_IMAGE_PIXELS`,
#: `valueImageConstants.ts`): 2 ** 28, a 16384 × 16384 image. A file of a few megabytes can inflate to far more, and
#: the limit is checked from the header, before anything is allocated. It replaces the limit of Pillow, which counts
#: the tiles of a TIFF rather than its pixels, and would decide by a setting of the process.
MAX_VALUE_IMAGE_PIXELS = 1 << 28

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_TIFF_SIGNATURES = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")  # classic TIFF and BigTIFF, both byte orders

# PNG color type -> channels. A palette (3) has one number per pixel, but it stands for a color.
_PNG_CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
_PNG_PALETTE = 3
# A chunk of a PNG: its length and its type, its data, then the CRC of its type and its data.
_PNG_CHUNK_HEAD = struct.Struct(">I4s")
_PNG_CRC = struct.Struct(">I")
_PNG_CRC_BYTES = _PNG_CRC.size
_PNG_HEADER, _PNG_IMAGE_DATA, _PNG_END = b"IHDR", b"IDAT", b"IEND"
# The IHDR chunk, the first of a PNG: 13 bytes of data, the width, the height, the bits of a number, the color type,
# then the methods of compression, of filter and of interlace; then its CRC. Every reader of value images checks it
# as libpng does (`png_handle_IHDR`): its length, its CRC and its methods, which PNG gives one value each, but the
# interlace method two, 0 for rows one after the other, 1 for the seven passes of Adam7.
_PNG_IHDR = struct.Struct(">IIBBBBB")
_PNG_HEADER_BYTES = len(_PNG_SIGNATURE) + _PNG_CHUNK_HEAD.size + _PNG_IHDR.size + _PNG_CRC_BYTES
_PNG_COMPRESSION_METHOD, _PNG_FILTER_METHOD = 0, 0
_PNG_NOT_INTERLACED, _PNG_ADAM7 = 0, 1
# The IDAT chunks of the copy of a PNG that Pillow decodes (`_png_for_pillow`) hold this many bytes at most. Pillow
# reads image data 64 KiB at a time, never past the end of a chunk, and once it has the rows it reads what follows
# as chunks: in chunks of 32 KiB, it reads each whole, is then at the end of one, and never reads bytes of data as
# a chunk.
_PNG_COPY_CHUNK_BYTES = 1 << 15
# The passes of Adam7, in the order that the data of an interlaced PNG holds them: the column and the row of the
# first pixel of each, then the columns and the rows from one of its pixels to the next. Every 8 rows of the image,
# the passes hold the same columns again.
_ADAM7_PASSES = ((0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4), (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2))
_ADAM7_ROWS = 8
# The one pass of a PNG that is not interlaced: all its rows, one after the other.
_ONE_PASS = ((0, 0, 1, 1),)
# Each row of a pass starts with a byte that names its filter.
_PNG_FILTER_BYTES = 1
# The image data of a PNG is zlib data (RFC 1950) whose header PNG allows: the method Deflate, a window of 2 ** 8 to
# 2 ** 15 bytes, a check of both bytes, and no preset dictionary. The Deflate data after it ends before its Adler-32,
# the checksum of the bytes that it gives.
_ZLIB_HEADER_BYTES = 2
_ZLIB_METHOD_MASK, _ZLIB_DEFLATE = 0x0F, 8
_ZLIB_WINDOW_SHIFT, _ZLIB_MAX_WINDOW_INFO = 4, 7
_ZLIB_HEADER_CHECK = 31
_ZLIB_PRESET_DICTIONARY = 0x20
# What zlib says of zlib data whose Adler-32 is not that of the bytes that it gives.
_ZLIB_WRONG_ADLER_32 = "incorrect data check"
# How many bytes of the image data of a PNG `with_data_checked` reads, and inflates, at a time: it counts them and
# keeps none, so that the check takes this memory whatever size the header says.
_PNG_DATA_STEP = 1 << 20

# The TIFF tags read here (TIFF 6.0): those that the browser reads (`TIFF_TAG`, `valueImageConstants.ts`), each by its
# first entry (`_tiff_entries`), and no other. Neither the Orientation nor the PhotometricInterpretation changes the
# numbers of a value image or their order (DATA-64): the first is never read, the second only to tell a palette.
_IMAGE_WIDTH, _IMAGE_LENGTH, _BITS_PER_SAMPLE, _COMPRESSION, _PHOTOMETRIC = 256, 257, 258, 259, 262
_FILL_ORDER, _STRIP_OFFSETS, _SAMPLES_PER_PIXEL, _ROWS_PER_STRIP, _STRIP_BYTE_COUNTS = 266, 273, 277, 278, 279
_PREDICTOR, _TILE_WIDTH, _TILE_LENGTH, _TILE_OFFSETS, _TILE_BYTE_COUNTS = 317, 322, 323, 324, 325
_SAMPLE_FORMAT = 339
# The tags of the size, the channels and the type, which the header of any TIFF reads, and those of how the numbers
# are stored, which it reads too of a TIFF that may be a value image: one channel of a type of DATA-62.
_HEADER_TAGS = frozenset(
    {
        _IMAGE_WIDTH,
        _IMAGE_LENGTH,
        _BITS_PER_SAMPLE,
        _COMPRESSION,
        _PHOTOMETRIC,
        _SAMPLES_PER_PIXEL,
        _SAMPLE_FORMAT,
    }
)
_PIXEL_TAGS = _HEADER_TAGS | {
    _FILL_ORDER,
    _STRIP_OFFSETS,
    _ROWS_PER_STRIP,
    _STRIP_BYTE_COUNTS,
    _PREDICTOR,
    _TILE_WIDTH,
    _TILE_LENGTH,
    _TILE_OFFSETS,
    _TILE_BYTE_COUNTS,
}
_TIFF_PALETTE = 3
# The Compression of a TIFF that stores its numbers as they are: the default. libtiff undoes a Predictor only after
# a compression, and reads past the tag of a TIFF stored so, as the browser does: such a TIFF is read here from its
# strips or its tiles, whatever its Predictor says.
_UNCOMPRESSED = 1
# SampleFormat -> kind of number: unsigned, signed and floating-point numbers, as numpy names them.
_TIFF_KINDS = {1: "uint", 2: "int", 3: "float"}
# TIFF field type -> struct format, for the field types of whole numbers.
_TIFF_FIELD_FORMATS = {1: "B", 3: "H", 4: "I", 6: "b", 8: "h", 9: "i", 13: "I", 16: "Q", 17: "q", 18: "Q"}
_MAX_TIFF_ENTRIES = 4096
_LZW, _DEFLATE, _PACKBITS, _OLD_DEFLATE = 5, 8, 32773, 32946


class _Codec(NamedTuple):
    """A compression of TIFF that every reader of value images decodes, as libtiff decodes it."""

    name: str  # as a message says it
    max_expansion: int  # the most bytes that one byte of its data gives (`MAX_DEFLATE_EXPANSION`, ...)
    takes_predictor: bool  # whether libtiff undoes a predictor after it: it reads past the Predictor tag of others


# The compressions of a value TIFF that every reader decodes, and no other: LZW, Deflate under its two numbers, and
# PackBits. JPEG loses numbers, and libjpeg makes up those of damaged data; LZMA, ZSTD, WebP and the others are
# refused alike, whatever the type, with the same advice.
_DEFLATE_CODEC = _Codec("Deflate", 1032, True)
_TIFF_CODECS = {
    _LZW: _Codec("LZW", 4096, True),
    _DEFLATE: _DEFLATE_CODEC,
    _OLD_DEFLATE: _DEFLATE_CODEC,
    _PACKBITS: _Codec("PackBits", 64, False),
}
# The names of other compressions that a message says; it names any other by its number.
_TIFF_COMPRESSION_NAMES = {6: "old-style JPEG", 7: "JPEG", 34925: "LZMA", 50000: "ZSTD", 50001: "WebP"}
# Predictor: none; horizontal differencing, of numbers of any type as whole numbers of their size; and the
# floating-point predictor, which libtiff undoes on floating-point numbers alone.
_NO_PREDICTOR, _HORIZONTAL_PREDICTOR, _FLOATING_POINT_PREDICTOR = 1, 2, 3
# FillOrder of bytes that store their bits least significant first, which libtiff reverses before it decodes
# them; it takes any other value for the default.
_REVERSED_FILL_ORDER = 2
# Each byte with its bits in the reverse order, by byte, as `bytes.translate` takes it, and as numpy indexes it.
_REVERSED_BITS = bytes(int(f"{byte:08b}"[::-1], 2) for byte in range(256))
_REVERSED_BITS_ARRAY = np.frombuffer(_REVERSED_BITS, dtype=np.uint8)
# libtiff reads the LZW of the TIFFs before TIFF 5.0, whose codes start with their least significant bit, when the
# data of a strip or a tile starts with 0 then an odd byte, its first two bytes; no reader of value images does.
_OLD_LZW_FIRST_BYTE, _OLD_LZW_FLAG, _OLD_LZW_HEAD_BYTES = 0, 1, 2
# The LZW of TIFF: the codes that clear the table, that end the data, and the first that adds a string; codes of 9
# bits after each clear, of 12 at most, which address a table of 4096 strings. libtiff counts 1024 strings more,
# which no code reaches, before it refuses a code past them (`CSIZE`, `tif_lzw.c`).
_LZW_CLEAR, _LZW_END, _LZW_FIRST_STRING = 256, 257, 258
_LZW_MIN_BITS, _LZW_MAX_BITS = 9, 12
_LZW_TABLE_SIZE = 1 << _LZW_MAX_BITS
_LZW_LIBTIFF_TABLE_SIZE = _LZW_TABLE_SIZE - 1 + 1024
# Data of which libtiff reads only the first bytes may give no byte for most of its codes: codes that clear the table,
# of 9 bits each, 8 of which take 9 bytes. `_lzw_decoded` skips a run of them that starts at a byte at once, 64 times
# 8 at a time, as the model server does, rather than a code at a time.
_LZW_EIGHT_CLEARS = int(f"{_LZW_CLEAR:09b}" * 8, 2).to_bytes(9, "big")
_LZW_CLEAR_RUNS = re.compile(
    b"(?:" + re.escape(_LZW_EIGHT_CLEARS * 64) + b")*(?:" + re.escape(_LZW_EIGHT_CLEARS) + b")*"
)
# PackBits: a header byte of 0 to 127 copies the bytes that follow it, and the header -128 stands for nothing: a run of
# them is skipped at once, to the next header, any other byte.
_PACKBITS_MAX_LITERAL = 127
_PACKBITS_NO_OPERATIONS = re.compile(rb"\x80*")
# The field types of the entries of the copy that libtiff decodes: SHORT, LONG and LONG8.
_SHORT, _LONG, _LONG8 = 3, 4, 16
# The copy that libtiff decodes (`_libtiff_copy`): a little-endian BigTIFF, whose header gives its byte order, its
# version and the size of its offsets, then where its first image lies. Each entry of an image is its tag, its field
# type and its count, then a field that holds its values when they fit in it, or else where they lie.
_LITTLE_ENDIAN_BIGTIFF = b"II+\x00\x08\x00\x00\x00"
_BIGTIFF_OFFSET, _BIGTIFF_ENTRY, _BIGTIFF_FIELD_BYTES = struct.Struct("<Q"), struct.Struct("<HHQ"), 8
# Its numbers: one sample of 8 bits per pixel, where 0 is black, which libtiff gives as they are.
_COPY_BITS, _MIN_IS_BLACK = 8, 1
# libtiff decodes the strips and the tiles of a copy that hold this many bytes at most, and that give as many, but a
# larger strip or tile alone: the copy holds their data, and the bytes that tiles give wait for their place in the
# image, where those of strips are decoded. A copy of every strip of a large image would take as much memory again as
# the image.
_LIBTIFF_BAND_BYTES = 1 << 24
# Strips or tiles that share their data take its rows of bytes from the first of them that decodes it, those of later
# bands from copies (`_decoded_bands`), which take this many bytes at most, as the data of a band: a file of a few
# megabytes may give an image of gigabytes whose strips each share the data of one before them.
_SHARED_ROWS_BYTES = 1 << 24
# The floating-point predictor is undone where libtiff decoded the bytes, these many bytes of rows at a time: only
# they are copied, before their numbers write over them.
_PLANE_ROWS_BYTES = 1 << 20
# Pillow decodes no strip that gives more bytes than a C int holds (`_decodeStrip`, `TiffDecode.c`). Only a strip or
# a tile of 2 ** 28 numbers of 8 bytes, as many as a value image holds, gives more: zlib inflates such Deflate data,
# and such LZW or PackBits data is refused, which the decoders here would take hours to decode.
_PILLOW_MAX_STRIP_BYTES = (1 << 31) - 1
# libtiff reads at most 10 times the bytes of a strip or a tile, and 4096 more, of the data of one that holds more
# than 1 MiB (`TIFFFillStrip`, `TIFFFillTile`): it refuses data that needs the bytes after them, which the browser
# reads. Each such strip or tile is decoded here as libtiff decodes it, but given whole (`_decoded_whole`).
_LIBTIFF_LARGE_DATA, _LIBTIFF_DATA_GROWTH, _LIBTIFF_DATA_MARGIN = 1 << 20, 10, 4096


class ImageFileError(ValueError):
    """An image file cannot be read, or an array is not an image (IO-142). The message names the file."""


class NotAnImageError(ImageFileError):
    """An array that reads well, and is not an image (IO-142). The message names the file.

    Its numbers are no real numbers of 8 to 64 bits, Python objects or records among them, or its shape
    holds no rows and columns. A file that cannot be read, such as a `.npy` cut short, or whose header
    gives a negative axis or does not parse, raises a plain `ImageFileError` instead: it is broken, and
    says nothing of the files beside it (IO-143).
    """


class _Undecodable(Exception):
    """What keeps a value image from being decoded, said after the name of its file (`ImageHeader.undecodable`)."""


# What reading a header raises on a file that does not open, or on bytes that make no header, whatever
# they are. A seek past what a stream of bytes can address raises OverflowError, as one to the first
# image of a BigTIFF at 2^64 - 1 does. numpy reads a `.npy` header that Python does not parse again as
# one that Python 2 wrote, whose tokens raise TokenError, as for a string left open or a character that
# prints nothing, or an IndentationError, a SyntaxError.
_UNREADABLE = (
    ValueError,
    TypeError,
    struct.error,
    OSError,
    EOFError,
    IndexError,
    OverflowError,
    tokenize.TokenError,
    SyntaxError,
)


@dataclass(frozen=True)
class ImageHeader:
    """What the header of an image file says, read without its pixels.

    Attributes:
        format: The file's format, as an image row records it: `NPY`, `PNG`, `TIFF`, or Pillow's name
            of another format, such as `JPEG`.
        width: Its number of columns.
        height: Its number of rows.
        channels: How many numbers each pixel holds.
        dtype: The type of these numbers, in the byte order of this machine, or None when numpy has no
            type for them: a palette, numbers of fewer than 8 bits, a format other than `.npy`, PNG and
            TIFF.
        undecodable: What keeps `decode` from decoding its pixels, said after the name of the file, with
            how to save it, as `is a TIFF compressed with JPEG, which cannot be decoded: save it without
            compression, or with LZW, Deflate or PackBits`; "" when its header says nothing of the kind.
            Only an image that may be a value image says so, of one number per pixel of a numpy type: one of
            no pixel, or of more than `MAX_VALUE_IMAGE_PIXELS`; a PNG whose IHDR chunk libpng refuses; a
            TIFF of another compression or predictor than every reader decodes, or whose strips or tiles
            cannot give its numbers, as far as their byte counts and the size of the file say. The header
            that `with_data_checked` gives says too what the data of a PNG or of a TIFF keeps from being
            decoded.
    """

    format: str
    width: int
    height: int
    channels: int = 1
    dtype: np.dtype | None = None
    undecodable: str = ""

    @property
    def dtype_name(self) -> str:
        """The numpy name of the type of its numbers, such as `uint16`, whatever their byte order, or ""."""
        return self.dtype.name if self.dtype is not None else ""

    def is_value_image(self, declared_dtype: str | None = None) -> bool:
        """Whether the image is a value image in a view that declares `declared_dtype` (data-model.md).

        Args:
            declared_dtype: The type that the view's pixel values declare, None when it declares none.

        Returns:
            True for a `.npy`, and for a PNG or a TIFF of one channel of whole numbers of more than 8 bits
            or of floating-point numbers, or of 8 bits of the declared type.
        """
        if self.format == "NPY":
            return True
        if self.format not in ("PNG", "TIFF") or self.channels != 1 or self.dtype is None:
            return False
        if self.dtype.itemsize > 1 or self.dtype.kind == "f":
            return True
        return self.dtype.name == declared_dtype


def is_npy(source: Path | bytes) -> bool:
    """Whether a file is a `.npy`, by its first bytes."""
    if isinstance(source, bytes):
        return source.startswith(NPY_MAGIC)
    with source.open("rb") as stream:
        return stream.read(len(NPY_MAGIC)) == NPY_MAGIC


def read_header(source: Path | bytes, name: str | None = None) -> ImageHeader:
    """Read the format, the size, the channels and the type of an image file, without its pixels.

    A `.npy` is read with `numpy.lib.format`, a TIFF from the tags of its first image, a PNG from its
    header, and a file of another format with Pillow. The format comes from the first bytes of the
    file, not from its name.

    Args:
        source: The file, or its bytes.
        name: The file's name in messages; the path's name when omitted.

    Returns:
        The header.

    Raises:
        NotAnImageError: The file is a `.npy` that reads well and does not hold one real number per
            pixel, in rows and columns (IO-142).
        ImageFileError: The file cannot be read, or is not an image that this function reads, or it
            is a `.npy` cut short, or whose header gives a negative axis or does not parse. The message
            names the file.
    """
    return _read_header(source, name or _name_of(source))[0]


def _read_header(source: Path | bytes, name: str) -> tuple[ImageHeader, _TiffLayout | None]:
    """The header of an image file (`read_header`), and of a TIFF that may be a value image, how it stores its numbers.

    Returns:
        The header, and the layout of a TIFF of one number per pixel whose header says nothing that keeps it from being
        decoded (`_tiff_layout`); None for any other file.
    """
    # Whatever its bytes, a file is refused with its name, never a crash, and so is a file that does not open.
    try:
        stream = _open(source)
    except OSError as error:
        raise ImageFileError(f"'{name}' cannot be read as an image: {error}") from None
    try:
        with stream:
            head = stream.read(16)
            stream.seek(0)
            if head.startswith(NPY_MAGIC):
                return _npy_header(stream, name), None
            if head.startswith(_PNG_SIGNATURE):
                return _png_header(stream.read(_PNG_HEADER_BYTES), name), None
            if head[:4] in _TIFF_SIGNATURES:
                return _tiff_header(stream, name)
    except ImageFileError:
        raise
    except _UNREADABLE as error:
        # A TokenError holds its message and where it stopped, which it prints as a tuple.
        why = error.args[0] if isinstance(error, tokenize.TokenError) and error.args else error
        raise ImageFileError(f"'{name}' cannot be read as an image: {why}: save it again") from None
    return _pillow_header(source, name), None


def with_data_checked(source: Path | bytes, header: ImageHeader) -> ImageHeader:
    """The header of a value image, whose `undecodable` says too what its data keeps from being decoded (DATA-64).

    The image data of a PNG of one number per pixel, its IDAT chunks joined, is checked as every reader of value
    images checks it: as zlib reads it given whole, in one call that asks for the bytes of the rows that its header
    says (`_inflated`). The data must give these bytes without a break. zlib then reads on as long as it gives no
    byte more, to the end of the Deflate data and its Adler-32, wherever their bytes lie, and must neither break nor
    find an Adler-32 that is not the checksum of the bytes. Data that ends there, before its Adler-32 or inside it,
    or that gives more bytes, is taken. Libraries check less: Pillow gives 0 for the rows of data that ends before
    them, and reads the Adler-32 only when it lies in the read that completes the rows. The data is inflated a piece
    at a time, and none of it is kept: the check takes the same memory whatever size the header says, and allocates
    nothing for the rows. Of a TIFF, the first bytes of each LZW strip or tile are read: no reader reads the LZW of
    the first TIFFs, which libtiff reads. Its strips and its tiles are otherwise decoded only by `decode`. The
    header of a `.npy` says already what keeps it from being decoded, as far as it can be known before decoding.

    Args:
        source: The file, or its bytes.
        header: Its header, as `read_header` reads it.

    Returns:
        The header; of a PNG or a TIFF whose data is refused so, one whose `undecodable` says why.
    """
    if header.format not in ("PNG", "TIFF") or header.channels != 1 or header.dtype is None or header.undecodable:
        return header
    try:
        with _open(source) as stream:
            if header.format == "PNG":
                undecodable = _png_data_undecodable(stream, header)
            else:
                undecodable = _tiff_data_undecodable(stream, header, _name_of(source))
    except OSError as error:
        undecodable = f"cannot be read as an image: {error}"
    return replace(header, undecodable=undecodable) if undecodable else header


def decode(source: Path | bytes, name: str | None = None) -> np.ndarray:
    """Read the pixels of an image of one channel into an array of rows and columns (DATA-64).

    The array has the type and the size of the file, whatever a dataset says of them, in the byte
    order of this machine. It holds the numbers that the file stores, in the order that it stores them,
    as every reader of value images gives them: a TIFF where 0 is white, or of any orientation, keeps
    them. A `.npy` is loaded without Python objects. A TIFF is read from its strips or its tiles, which
    libtiff decompresses under Pillow when they are compressed, from a copy that holds only them
    (`_libtiff_band`); its predictor and its byte order are undone here. A PNG is read with Pillow, once
    zlib takes its image data (`with_data_checked`), from a copy that holds its IHDR chunk and its image
    data alone (`_decode_png`). Neither copy goes through Pillow's limit on the size of an image: a value
    image of more than `MAX_VALUE_IMAGE_PIXELS` is refused from its header, before anything is allocated.

    Args:
        source: The file, or its bytes.
        name: The file's name in messages; the path's name when omitted.

    Returns:
        The pixels, `height` rows of `width` numbers.

    Raises:
        ImageFileError: The file is not an image of one channel, or nothing here decodes it, or its data
            cannot give its numbers, such as a PNG whose image data zlib refuses. The message names the
            file, says why, and how to save it.
    """
    name = name or _name_of(source)
    header, layout = _read_header(source, name)
    if header.channels != 1 or header.dtype is None:
        raise ImageFileError(
            f"'{name}' is not an image of one number per pixel of a numpy type: save it with one channel of a "
            "numpy type"
        )
    if header.undecodable:
        raise ImageFileError(f"'{name}' {header.undecodable}")
    try:
        if header.format == "NPY":
            with _open(source) as stream:
                array = np.load(stream, allow_pickle=False)
            pixels = array.reshape(header.height, header.width)
        elif header.format == "TIFF":
            assert layout is not None  # the header of a TIFF that says nothing of the kind has its layout
            pixels = _decode_tiff(source, header, layout)
        else:
            pixels = _decode_png(source, header, name)
    except ImageFileError:
        raise
    except _Undecodable as why:
        raise ImageFileError(f"'{name}' {why}") from None
    except Exception as error:
        raise ImageFileError(f"'{name}' cannot be decoded: {error}: save it again") from None
    if pixels.shape != (header.height, header.width) or pixels.dtype.name != header.dtype_name:
        raise ImageFileError(
            f"'{name}' decodes as {pixels.dtype.name} numbers in {pixels.shape}, where its header says "
            f"{header.dtype_name} numbers in {(header.height, header.width)}: save it again"
        )
    return pixels.astype(header.dtype, copy=False)


# ---------------------------------------------------------------------------
# .npy
# ---------------------------------------------------------------------------


def _npy_header(stream: io.BufferedIOBase, name: str) -> ImageHeader:
    """Read a `.npy` header, and refuse an array that is not an image (IO-142), or more data than the file holds.

    An array that reads well and is not an image raises `NotAnImageError`; a file that does not read, or
    that is cut short, a plain `ImageFileError`.
    """
    version = npy_format.read_magic(stream)
    length_format = _NPY_HEADER_LENGTHS.get(version)
    if length_format is None:
        raise ImageFileError(
            f"'{name}' cannot be read as an image: numpy writes no .npy of version {version[0]}.{version[1]}: save "
            "it again with numpy"
        )
    _check_npy_header_length(stream, length_format, name)
    try:
        shape, _, dtype = _read_npy_header(stream, version)
    except (MemoryError, RecursionError):
        # Python's parser gives up on an expression nested too deep ("too complex to parse"). The header holds
        # at most _NPY_MAX_HEADER_LENGTH characters: neither error comes from the memory of the machine.
        raise ImageFileError(
            f"'{name}' cannot be read as an image: its header is nested too deep to parse: save it again with numpy"
        ) from None
    data_start = stream.tell()  # the numbers follow the header
    if dtype.hasobject:
        raise NotAnImageError(f"'{name}' holds Python objects, which are never loaded: save it as an array of numbers")
    native = dtype.newbyteorder("=")
    if dtype.kind not in "iuf" or native.name not in PIXEL_DTYPES:
        raise NotAnImageError(
            f"'{name}' holds values of type {dtype}, where an image holds one real number per pixel, an integer or a "
            "floating-point number of 8 to 64 bits: save it as an array of such numbers"
        )
    shape = tuple(shape)
    if any(length < 0 for length in shape):
        # numpy writes no such header, and loads none: "negative dimensions are not allowed".
        raise ImageFileError(
            f"'{name}' cannot be read as an image: its header gives the shape {shape}, and an axis has no "
            "negative length: save it again"
        )
    size = _rows_and_columns(shape)
    if size is None:
        raise NotAnImageError(
            f"'{name}' holds an array of shape {shape}, and an image holds one number per pixel, in rows and "
            "columns: save it as an array of rows and columns"
        )
    # A file cut short does not hold one number per pixel (IO-142); the numbers are never read here.
    needed = math.prod(shape) * dtype.itemsize
    held = stream.seek(0, io.SEEK_END) - data_start
    if held < needed:
        raise ImageFileError(
            f"'{name}' is a .npy cut short: its shape {shape} of {native.name} numbers takes {needed} bytes, and "
            f"it holds {held} after its header: save it again"
        )
    (height, width) = size
    undecodable = _too_many_pixels(width, height) if width * height > MAX_VALUE_IMAGE_PIXELS else ""
    return ImageHeader(format="NPY", width=width, height=height, dtype=native, undecodable=undecodable)


def _read_npy_header(stream: io.BufferedIOBase, version: tuple[int, int]) -> tuple[tuple[int, ...], bool, np.dtype]:
    """Read the header of a `.npy` after its version, as `numpy.load` reads it: its shape, its order and its type.

    numpy reads a header of version 3.0, which is UTF-8, with the function that its readers of the versions 1.0 and
    2.0 call, which it does not export: numpy 2 keeps it in `numpy.lib._format_impl`, numpy 1.26 in
    `numpy.lib.format`.
    """
    if version == (1, 0):
        return npy_format.read_array_header_1_0(stream, max_header_size=_NPY_MAX_HEADER_LENGTH)
    if version == (2, 0):
        return npy_format.read_array_header_2_0(stream, max_header_size=_NPY_MAX_HEADER_LENGTH)
    try:
        format_module: Any = importlib.import_module("numpy.lib._format_impl")
    except ImportError:
        format_module = npy_format
    return format_module._read_array_header(stream, version, max_header_size=_NPY_MAX_HEADER_LENGTH)


def _check_npy_header_length(stream: io.BufferedIOBase, length_format: str, name: str) -> None:
    """Refuse a `.npy` header longer than its file holds, or than numpy reads, before numpy reads it.

    A header that the file holds in full and that is longer than numpy reads describes records, not an
    image (`NotAnImageError`); one that the file does not hold in full is cut short.

    numpy reads as many bytes as the header says it holds, and a stream of a file makes room for each
    byte that a read asks for: a header that says it holds 4 GiB would take 4 GiB of memory.
    """
    start = stream.tell()
    length_bytes = stream.read(struct.calcsize(length_format))
    held = stream.seek(0, io.SEEK_END) - start - len(length_bytes)
    stream.seek(start)
    if len(length_bytes) < struct.calcsize(length_format):
        raise ImageFileError(f"'{name}' cannot be read as an image: its header is cut short: save it again")
    (length,) = struct.unpack(length_format, length_bytes)
    if length > held:
        raise ImageFileError(f"'{name}' cannot be read as an image: its header is cut short: save it again")
    if length > _NPY_MAX_HEADER_LENGTH:
        # numpy writes such a header for a record of hundreds of named fields, where an array of numbers
        # needs a hundred characters or so, and 64 axes at most.
        raise NotAnImageError(
            f"'{name}' has a header of {length} characters, as numpy writes for records, where an image holds one "
            "real number per pixel: save it as an array of numbers"
        )


def _rows_and_columns(shape: tuple[int, ...]) -> tuple[int, int] | None:
    """The rows and the columns of an array, where an axis of length 1 beside them does not count (IO-142).

    The rows come before the columns. When a single axis is longer than 1, it is the columns if it is
    the last axis, and the rows otherwise: (1, 640) is one row, (480, 1) and (480, 1, 1) one column.
    An array with an axis of length 0 holds no pixel, and the caller refuses a negative length.
    """
    if len(shape) < 2 or 0 in shape:
        return None
    long_axes = [position for position, length in enumerate(shape) if length != 1]
    if len(long_axes) > 2:
        return None
    if len(long_axes) == 2:
        return shape[long_axes[0]], shape[long_axes[1]]
    if not long_axes:
        return 1, 1
    position = long_axes[0]
    return (1, shape[position]) if position == len(shape) - 1 else (shape[position], 1)


# ---------------------------------------------------------------------------
# PNG
# ---------------------------------------------------------------------------


def _png_header(head: bytes, name: str) -> ImageHeader:
    """Read the size and the type of a PNG from its IHDR chunk, which is checked as libpng checks it.

    Of a PNG that may be a value image, of one number per pixel of 8 or 16 bits, `undecodable` says what libpng
    refuses of its IHDR chunk, as every reader of value images refuses it (`png_handle_IHDR`): another length than
    13 bytes, a CRC that is not its own, another compression method or filter method than 0, another interlace method
    than 0 and 1; and a size of no pixel, or of more than `MAX_VALUE_IMAGE_PIXELS`. Pillow, which decodes a copy
    that keeps this chunk (`_png_for_pillow`), reads a few of them otherwise: any interlace method but 0 as Adam7.
    Pillow reads a PNG of other numbers, as it reads any ordinary image.
    """
    if len(head) < len(_PNG_SIGNATURE) + _PNG_CHUNK_HEAD.size + _PNG_IHDR.size:
        raise ImageFileError(f"'{name}' is a PNG without its header: save it again")
    length, kind = _PNG_CHUNK_HEAD.unpack_from(head, len(_PNG_SIGNATURE))
    if kind != _PNG_HEADER:
        raise ImageFileError(f"'{name}' is a PNG without its header: save it again")
    width, height, bit_depth, color_type, compression, filter_method, interlace = _PNG_IHDR.unpack_from(
        head, len(_PNG_SIGNATURE) + _PNG_CHUNK_HEAD.size
    )
    if color_type not in _PNG_CHANNELS:
        raise ImageFileError(f"'{name}' is a PNG of an unknown color type {color_type}: save it again")
    # PNG stores whole numbers without a sign; a palette's numbers stand for colors.
    dtype = np.dtype(f"uint{bit_depth}") if bit_depth in (8, 16) and color_type != _PNG_PALETTE else None
    header = ImageHeader(format="PNG", width=width, height=height, channels=_PNG_CHANNELS[color_type], dtype=dtype)
    if header.channels != 1 or dtype is None:
        return header
    # The CRC of the chunk follows its data, and is that of its type and its data.
    kind_at = len(_PNG_SIGNATURE) + _PNG_CHUNK_HEAD.size - len(_PNG_HEADER)
    crc_at = len(_PNG_SIGNATURE) + _PNG_CHUNK_HEAD.size + _PNG_IHDR.size
    why = ""  # as the browser says it (`checkHeaderChunk`, `png.ts`)
    if length != _PNG_IHDR.size:
        why = f"it holds {length} bytes, where it must hold {_PNG_IHDR.size}"
    elif len(head) < crc_at + _PNG_CRC_BYTES:
        why = "the file ends inside it"
    elif zlib.crc32(head[kind_at:crc_at]) != _PNG_CRC.unpack_from(head, crc_at)[0]:
        why = "its CRC does not match its bytes, so the file is damaged"
    elif compression != _PNG_COMPRESSION_METHOD:
        why = f"it says the compression method {compression}, which PNG does not have"
    elif filter_method != _PNG_FILTER_METHOD:
        why = f"it says the filter method {filter_method}, which PNG does not have"
    elif interlace not in (_PNG_NOT_INTERLACED, _PNG_ADAM7):
        why = f"it says the interlace method {interlace}, which PNG does not have"
    if why:
        return replace(header, undecodable=f"is a PNG whose IHDR chunk cannot be read: {why}: save it again")
    if width == 0 or height == 0:
        return replace(header, undecodable=f"is a PNG of {width} × {height} pixels: save it again")
    if width * height > MAX_VALUE_IMAGE_PIXELS:
        return replace(header, undecodable=_too_many_pixels(width, height))
    return header


def _decode_png(source: Path | bytes, header: ImageHeader, name: str) -> np.ndarray:
    """Read a PNG of one number per pixel with Pillow, once zlib takes its image data (`_png_data_undecodable`).

    Pillow reads a copy of the PNG that holds its IHDR chunk and its image data alone (`_png_for_pillow`): it gives
    the numbers of these chunks, as the browser reads them, whatever the others hold. Handed the file, it refuses a
    text or an ICC profile that inflates past 1 MiB, a chunk before the image data whose CRC is not its own, or a
    chunk after it that the file cuts short, and takes the size of a second IHDR chunk. It opens the copy without its
    limit on the size of an image, which counts its pixels as a setting of the process says: the header checks
    `MAX_VALUE_IMAGE_PIXELS` (`_png_header`).
    """
    data = source if isinstance(source, bytes) else source.read_bytes()
    undecodable = _png_data_undecodable(io.BytesIO(data), header)
    if undecodable:
        # Before anything is allocated for its pixels, past the bytes that the data gives: Pillow allocates the rows
        # that the header says.
        raise ImageFileError(f"'{name}' {undecodable}")
    import PIL.PngImagePlugin

    # Not through `PIL.Image.open`, which checks Pillow's limit; loading the image does not. Pillow reads the IHDR
    # chunk of the copy as `_png_header` checks it.
    with PIL.PngImagePlugin.PngImageFile(io.BytesIO(_png_for_pillow(data))) as image:
        return np.asarray(image)


def _png_data_undecodable(stream: io.BufferedIOBase, header: ImageHeader) -> str:
    """What the image data of a PNG of one number per pixel keeps from being decoded, said after the name of the file.

    It is "" when zlib, given the data whole, gives the bytes of the rows that the header says and takes the data,
    whatever follows (`_inflated`).
    """
    assert header.dtype is not None
    stream.seek(len(_PNG_SIGNATURE) + _PNG_CHUNK_HEAD.size)
    interlaced = _PNG_IHDR.unpack(stream.read(_PNG_IHDR.size))[-1] == _PNG_ADAM7
    sample_bytes = header.dtype.itemsize
    passes = _png_passes(header.width, header.height, interlaced)
    needed = sum(rows * (_PNG_FILTER_BYTES + columns * sample_bytes) for _, _, columns, rows in passes)
    inflated = _inflated(_png_image_data(stream), needed)
    height, broken = header.height, inflated.broken
    if broken and not inflated.at_the_end:
        return f"is a PNG whose image data breaks before it gives its {height} rows ({broken}): save it again"
    if broken and _ZLIB_WRONG_ADLER_32 in broken:
        # As the browser says it.
        why = "its Adler-32 checksum does not match the bytes that it gives, so the file is damaged: save it again"
        return f"is a PNG whose image data cannot be decoded: {why}"
    if broken:
        return f"is a PNG whose image data breaks at the end of its {height} rows ({broken}): save it again"
    if inflated.given < needed:
        given = _png_rows_given(passes, sample_bytes, height, inflated.given)
        return f"is a PNG cut short, whose image data gives {given} of its {height} rows: save it again"
    return ""


def _png_passes(width: int, height: int, interlaced: bool) -> list[tuple[int, int, int, int]]:
    """The passes of a PNG that hold pixels, in the order of its data, as (first row, rows apart, columns, rows)."""
    passes = []
    for left, top, across, down in _ADAM7_PASSES if interlaced else _ONE_PASS:
        columns, rows = _pass_length(width, left, across), _pass_length(height, top, down)
        if columns and rows:
            passes.append((top, down, columns, rows))
    return passes


def _pass_length(side: int, first: int, step: int) -> int:
    """The columns or the rows of a pass over a side of an image, from `first`, `step` apart."""
    return (side - first + step - 1) // step if side > first else 0


def _png_image_data(stream: io.BufferedIOBase, step: int = _PNG_DATA_STEP) -> Iterator[bytes]:
    """The image data of a PNG, in pieces of `step` bytes at most, from its IDAT chunks, none across two of them.

    The chunks follow one another, and the data ends at the first other chunk after them, as Pillow and the browser
    read it, or where the file ends. Their CRCs are not read: Pillow does not read them.
    """
    stream.seek(len(_PNG_SIGNATURE))
    in_data = False
    while len(head := stream.read(_PNG_CHUNK_HEAD.size)) == _PNG_CHUNK_HEAD.size:
        length, kind = _PNG_CHUNK_HEAD.unpack(head)
        if kind != _PNG_IMAGE_DATA:
            if in_data or kind == _PNG_END:
                return
            stream.seek(length + _PNG_CRC_BYTES, io.SEEK_CUR)
            continue
        in_data = True
        while length:
            # A piece at a time: a length that the file does not hold allocates nothing.
            piece = stream.read(min(length, step))
            if not piece:
                return  # the file ends in the chunk
            length -= len(piece)
            yield piece
        stream.seek(_PNG_CRC_BYTES, io.SEEK_CUR)


class _Inflated(NamedTuple):
    """How zlib reads zlib data given whole, in one call that asks for a number of bytes (`_inflated`)."""

    given: int  # the bytes that it gives, those asked for at most
    broken: str  # what zlib says of where it breaks; "" when it does not
    at_the_end: bool  # whether it breaks once it gave all the bytes but the last


def _inflated(pieces: Iterator[bytes], needed: int) -> _Inflated:
    """Inflate zlib data, given in pieces, as zlib reads it given whole, in one call that asks for `needed` bytes.

    zlib gives the bytes, then reads on as long as it gives no byte more: to the end of the Deflate data, then its
    Adler-32, which it checks against the bytes. It stops before the first byte past them, or where the data ends.
    Up to the last of the bytes, the data is inflated a piece at a time, and none of them is kept; zlib then gives the
    last one, and reads on, from there, with the data that follows (`_read_on`).
    """
    if needed == 0:
        return _Inflated(0, "", False)  # an image of no pixel, which Pillow refuses
    head = b""
    for piece in pieces:  # the zlib header may lie in two chunks
        head += piece
        if len(head) >= _ZLIB_HEADER_BYTES:
            break
    if len(head) < _ZLIB_HEADER_BYTES:
        return _Inflated(0, "", False)
    if not _png_allows(head):
        return _Inflated(0, "its zlib header is not one that PNG allows", False)
    # The window of 32 KiB that zlib keeps whatever smaller one a header gives, as Pillow and the browser inflate the
    # data: data whose distances reach past the window of its header decodes, as theirs does. zlib refuses a header
    # that gives a larger window, or a preset dictionary, which the check above refuses first.
    inflater = zlib.decompressobj()
    data, given = head, 0
    while given < needed - 1:
        try:
            out = inflater.decompress(data, min(needed - 1 - given, _PNG_DATA_STEP))
        except zlib.error as error:
            return _Inflated(given, str(error), False)
        given += len(out)
        data = inflater.unconsumed_tail
        if inflater.eof:
            return _Inflated(given, "", False)  # the data ends before the bytes
        if not out and not data:
            data = next(pieces, b"")
            if not data:
                return _Inflated(given, "", False)  # it runs out
    last = _read_on(inflater, data, pieces)
    if isinstance(last, str):
        return _Inflated(given, last, True)
    return _Inflated(given + len(last), "", False)


def _read_on(inflater: Any, data: bytes, pieces: Iterator[bytes]) -> bytes | str:
    """Give the last byte that zlib data must give, and read on as zlib reads on in one call that asks for them all.

    zlib then reads, as long as it gives no byte more, what holds no byte: the end of the Deflate data and its
    Adler-32, wherever their bytes lie, or empty Deflate blocks. It is handed `data`, the data from where the
    inflater stopped, in a call that asks for one byte. When it reads all of it, and gives no byte more, it may read
    further: it is handed more each time, twice as much, from the same place, until it stops before the end of what
    it is handed, or the data ends.

    Returns:
        The byte, or no byte when the data ends before it; else what zlib says of where it breaks.
    """
    while True:
        trial = inflater.copy()
        try:
            out = trial.decompress(data, 1)
        except zlib.error as error:
            return str(error)
        if not (trial.eof or trial.unconsumed_tail):
            more = b"".join(_pieces_of(pieces, max(len(data), 1)))
            if more:
                data += more
                continue
        return out


def _pieces_of(pieces: Iterator[bytes], size: int) -> Iterator[bytes]:
    """The next pieces of data, up to `size` bytes or more, as many as are left."""
    taken = 0
    while taken < size and (piece := next(pieces, b"")):
        taken += len(piece)
        yield piece


def _png_allows(head: bytes) -> bool:
    """Whether a zlib header is one that PNG allows: Deflate, a window of 32 KiB at most, no preset dictionary."""
    method, flags = head[0], head[1]
    return (
        method & _ZLIB_METHOD_MASK == _ZLIB_DEFLATE
        and method >> _ZLIB_WINDOW_SHIFT <= _ZLIB_MAX_WINDOW_INFO
        and int.from_bytes(head[:_ZLIB_HEADER_BYTES], "big") % _ZLIB_HEADER_CHECK == 0
        and not flags & _ZLIB_PRESET_DICTIONARY
    )


def _png_for_pillow(data: bytes) -> bytes:
    """A copy of a PNG of its first chunk, its IHDR chunk, as the file holds it, then its image data, and its end.

    The image data is that of its consecutive IDAT chunks, as the check reads it (`_png_image_data`), in IDAT chunks
    of `_PNG_COPY_CHUNK_BYTES` bytes at most. Pillow checks the CRC of the IHDR chunk, and reads its size, its type and
    its interlace method, as in the file.
    """
    length, _ = _PNG_CHUNK_HEAD.unpack_from(data, len(_PNG_SIGNATURE))  # of the IHDR chunk (`_png_header`)
    parts = [data[: len(_PNG_SIGNATURE) + _PNG_CHUNK_HEAD.size + length + _PNG_CRC_BYTES]]
    for piece in _png_image_data(io.BytesIO(data), _PNG_COPY_CHUNK_BYTES):
        parts += _png_chunk(_PNG_IMAGE_DATA, piece)
    parts += _png_chunk(_PNG_END)
    return b"".join(parts)


def _png_chunk(kind: bytes, data: bytes = b"") -> list[bytes]:
    """The parts of a chunk of a PNG of these bytes: its length and its type, the bytes, then its CRC."""
    return [_PNG_CHUNK_HEAD.pack(len(data), kind), data, _PNG_CRC.pack(zlib.crc32(data, zlib.crc32(kind)))]


def _png_rows_given(passes: list[tuple[int, int, int, int]], sample_bytes: int, height: int, given: int) -> int:
    """How many rows of a PNG its image data gives in full, when it inflates to `given` bytes.

    The data holds each pass after the one before it: a pass that the data ends in gives its first rows, and the
    passes after it none. A row of the image is given when each pass that holds pixels of it gives its row of them.
    """
    # Of each pass, its first row, the rows between two of its rows, and the first row of the image past those
    # that it gives.
    ends = []
    for top, down, columns, rows in passes:
        row_bytes = _PNG_FILTER_BYTES + columns * sample_bytes
        full = min(rows, given // row_bytes)
        given = given - rows * row_bytes if full == rows else 0
        ends.append((top, down, top + full * down))
    # Which passes hold pixels of a row depends only on its remainder in 8 rows. Of the rows of a remainder, those
    # before the first row that one of their passes does not give are given.
    given_rows = 0
    for remainder in range(_ADAM7_ROWS):
        end = min([height] + [past for top, down, past in ends if remainder % down == top])
        given_rows += max(0, (end - remainder + _ADAM7_ROWS - 1) // _ADAM7_ROWS)
    return given_rows


# ---------------------------------------------------------------------------
# TIFF
# ---------------------------------------------------------------------------


class _TiffEntry(NamedTuple):
    """The entry of a tag in a TIFF's first image, its values not read."""

    field_type: int
    value_count: int  # the number of its values
    field: bytes  # its values when they fit in it, else the offset where they lie


def _tiff_entries(stream: io.BufferedIOBase, name: str) -> tuple[str, bool, dict[int, _TiffEntry]]:
    """Read the entries of a TIFF's first image, in either byte order, classic or BigTIFF, without their values.

    Of a tag that the image names twice, the first entry counts, whatever it holds, as libtiff and the browser read
    it: libtiff warns that the tags are not sorted, and ignores the others. A table cut short gives the entries that
    it holds.

    Returns:
        The byte order, `<` or `>`; whether the file is a BigTIFF; and the entry of each tag, in the order of the
        file.
    """
    stream.seek(0)
    head = stream.read(16)
    order = "<" if head[:2] == b"II" else ">"
    big = struct.unpack(order + "H", head[2:4])[0] == 43
    count_format, offset_format = ("Q", "Q") if big else ("H", "I")
    entry_size, inline_size = (20, 8) if big else (12, 4)
    (ifd_offset,) = struct.unpack(order + offset_format, head[8:16] if big else head[4:8])

    stream.seek(ifd_offset)
    (listed,) = struct.unpack(order + count_format, stream.read(struct.calcsize(count_format)))
    if not 0 < listed <= _MAX_TIFF_ENTRIES:
        raise ImageFileError(f"'{name}' is a TIFF whose first image has {listed} tags: save it again")
    table = stream.read(listed * entry_size)
    entries: dict[int, _TiffEntry] = {}
    for start in range(0, len(table) - entry_size + 1, entry_size):
        field_start = start + entry_size - inline_size
        tag, field_type, count = struct.unpack(order + "HH" + offset_format, table[start:field_start])
        if tag not in entries:
            field = table[field_start : start + entry_size]
            entries[tag] = _TiffEntry(field_type, count, field)
    return order, big, entries


def _entry_values(
    stream: io.BufferedIOBase, order: str, big: bool, entry: _TiffEntry, field_format: str, file_size: int
) -> tuple[int, ...] | None:
    """The values of a TIFF's entry; None, unread, when they lie past its end."""
    size = entry.value_count * struct.calcsize(field_format)
    if size <= len(entry.field):
        data = entry.field[:size]
    else:
        (place,) = struct.unpack(order + ("Q" if big else "I"), entry.field)
        if place + size > file_size:
            return None
        stream.seek(place)
        data = stream.read(size)
    return struct.unpack(f"{order}{entry.value_count}{field_format}", data)


def _tiff_tags(stream: io.BufferedIOBase, name: str, wanted: frozenset[int]) -> tuple[str, dict[int, tuple[int, ...]]]:
    """Read the tags of a TIFF's first image that hold whole numbers, in either byte order, classic or BigTIFF.

    A tag of no value, or whose first entry holds no whole number, counts as a missing tag, whose default applies,
    as the browser reads it (`readTiffFile`, `tiff.ts`). Of a tag that the image names twice, the first entry
    counts (`_tiff_entries`); of a tag of one value, such as the width, the first value counts.

    Returns:
        The byte order, `<` or `>`, and the values of the wanted tags that the file holds.

    Raises:
        _Undecodable: The values of a wanted tag lie past the end of the file.
    """
    file_size = stream.seek(0, io.SEEK_END)
    order, big, entries = _tiff_entries(stream, name)
    tags: dict[int, tuple[int, ...]] = {}
    for tag, entry in entries.items():
        field_format = _TIFF_FIELD_FORMATS.get(entry.field_type)
        if tag not in wanted or field_format is None or entry.value_count == 0:
            continue
        values = _entry_values(stream, order, big, entry, field_format, file_size)
        if values is None:
            raise _Undecodable(f"is a TIFF whose tag {tag} lies past its end: save it again")
        tags[tag] = values
    return order, tags


def _tiff_header(stream: io.BufferedIOBase, name: str) -> tuple[ImageHeader, _TiffLayout | None]:
    """The size, the channels and the type of a TIFF's first image, from its tags, never from Pillow's mode.

    Of a TIFF that may be a value image, of one channel of a type of DATA-62, it reads too how its numbers are
    stored, as every reader of value images reads it (`_tiff_layout`): its `undecodable` says what keeps them from
    being decoded, as far as its tags and the size of the file say. Neither changes a TIFF of other numbers.

    Returns:
        The header, and how the TIFF stores its numbers, which `decode` reads them from; None when its header says
        what keeps them from being decoded, or of a TIFF of other numbers.
    """
    try:
        _, tags = _tiff_tags(stream, name, _HEADER_TAGS)
    except _Undecodable as why:
        raise ImageFileError(f"'{name}' {why}") from None
    if _IMAGE_WIDTH not in tags or _IMAGE_LENGTH not in tags:
        raise ImageFileError(f"'{name}' is a TIFF without its width or its height: save it again")
    channels = tags.get(_SAMPLES_PER_PIXEL, (1,))[0]
    bits = set(tags.get(_BITS_PER_SAMPLE, (1,)))  # one bit per sample when the tag is missing
    kinds = {_TIFF_KINDS.get(sample_format) for sample_format in tags.get(_SAMPLE_FORMAT, (1,))}
    dtype = None
    if len(bits) == 1 and len(kinds) == 1 and tags.get(_PHOTOMETRIC, (1,))[0] != _TIFF_PALETTE:
        (bit_count,), (kind,) = bits, kinds
        if f"{kind}{bit_count}" in PIXEL_DTYPES:
            dtype = np.dtype(f"{kind}{bit_count}")
    header = ImageHeader(
        format="TIFF", width=tags[_IMAGE_WIDTH][0], height=tags[_IMAGE_LENGTH][0], channels=channels, dtype=dtype
    )
    if channels != 1 or dtype is None:
        return header, None
    try:
        return header, _tiff_layout(stream, header, name)
    except _Undecodable as why:
        return replace(header, undecodable=str(why)), None


def _tiff_data_undecodable(stream: io.BufferedIOBase, header: ImageHeader, name: str) -> str:
    """What the data of a TIFF of one number per pixel keeps from being decoded, as far as its first bytes say.

    Each LZW strip or tile must not start as the LZW of the first TIFFs (`_part_data`), which libtiff reads and no
    reader of value images does. What else its strips and its tiles hold, `decode` reads.
    """
    try:
        layout = _tiff_layout(stream, header, name)
        if layout.compression == _LZW:
            for part in layout.parts:
                stream.seek(part.offset)
                _part_data(layout, part, stream.read(min(part.held, _OLD_LZW_HEAD_BYTES)))
    except _Undecodable as why:
        return str(why)
    return ""


class _TiffPart(NamedTuple):
    """A strip or a tile of a TIFF: where its data lies, and where its numbers go (`_tiff_layout`)."""

    offset: int
    held: int  # the bytes of its data: as many as its byte count says, of those that the file holds from its offset
    byte_count: int  # the bytes that its byte count says
    rows: int  # the rows of numbers that its data gives: a tile gives the whole tile, past the image too
    columns: int
    top: int  # the row and the column of the image where its first number goes
    left: int


class _TiffLayout(NamedTuple):
    """How a TIFF stores the numbers of its first image, as every reader of value images reads its tags."""

    order: str  # its byte order, `<` or `>`
    kind: str  # "strip" or "tile"
    compression: int  # the number of its compression
    codec: _Codec | None  # the compression of its strips or its tiles; None when they hold the numbers as they are
    predictor: int  # what libtiff undoes after the compression
    reversed_bits: bool  # whether libtiff reverses the bits of each byte of their data before it decodes it
    parts: list[_TiffPart]


def _tiff_layout(stream: io.BufferedIOBase, header: ImageHeader, name: str) -> _TiffLayout:
    """How a TIFF of one number per pixel stores its numbers, read from its tags and the size of its file.

    As the browser reads them (`decodeTiff`, `tiff.ts`), the size first: an image of no pixel, or of more than
    `MAX_VALUE_IMAGE_PIXELS`, is refused. Its numbers are stored as they are, or compressed with LZW, Deflate or
    PackBits, and an LZW or a Deflate strip or tile has a predictor that libtiff undoes: none, horizontal differencing,
    or, of floating-point numbers, the floating-point predictor. Each strip or tile holds the bytes that its byte
    count gives, of those that the file holds from its offset, and must be able to give the bytes that its rows need,
    a tile of the whole tile: as they are, it holds them; compressed, they are no more than the most that its codec
    gives of these bytes. A TIFF stored without compression may leave out the byte counts of its strips or its tiles,
    which hold then the bytes of their numbers. A compressed tile is decoded whole, past the edges of the image too:
    it holds no more pixels than an image. Pillow decodes no strip or tile of more than `_PILLOW_MAX_STRIP_BYTES`.

    Raises:
        _Undecodable: The TIFF is of a size, a compression or a predictor that no reader decodes, or its strips or its
            tiles do not say where they lie, or cannot give the numbers of its image.
    """
    assert header.dtype is not None
    width, height, item_bytes = header.width, header.height, header.dtype.itemsize
    if width <= 0 or height <= 0:
        raise _Undecodable(f"is a TIFF of {width} × {height} pixels: save it again")
    if width * height > MAX_VALUE_IMAGE_PIXELS:
        raise _Undecodable(_too_many_pixels(width, height))
    file_size = stream.seek(0, io.SEEK_END)
    order, tags = _tiff_tags(stream, name, _PIXEL_TAGS)
    compression = tags.get(_COMPRESSION, (_UNCOMPRESSED,))[0]
    codec = _TIFF_CODECS.get(compression)
    if compression != _UNCOMPRESSED and codec is None:
        compressed_with = _TIFF_COMPRESSION_NAMES.get(compression, f"the compression {compression}")
        raise _Undecodable(
            f"is a TIFF compressed with {compressed_with}, which cannot be decoded: save it without compression, or "
            "with LZW, Deflate or PackBits"
        )
    predictor = tags.get(_PREDICTOR, (_NO_PREDICTOR,))[0] if codec is not None and codec.takes_predictor else 1
    if predictor not in (_NO_PREDICTOR, _HORIZONTAL_PREDICTOR) and not (
        predictor == _FLOATING_POINT_PREDICTOR and header.dtype.kind == "f"
    ):
        raise _Undecodable(
            f"is a TIFF of {header.dtype_name} numbers stored with the predictor {predictor}, which cannot be "
            "decoded: save it without a predictor"
        )
    if _TILE_OFFSETS in tags:
        columns, rows = tags.get(_TILE_WIDTH, (0,))[0], tags.get(_TILE_LENGTH, (0,))[0]
        if codec is not None and (columns <= 0 or rows <= 0 or _TILE_BYTE_COUNTS not in tags):
            raise _Undecodable(
                "is a compressed TIFF whose tiles do not say their size and what they hold: save it again"
            )
        if columns <= 0 or rows <= 0:
            raise _Undecodable("is a TIFF of tiles that do not say their size: save it again")
        if codec is not None and columns * rows > MAX_VALUE_IMAGE_PIXELS:
            # libtiff decodes a whole tile: one of more pixels than an image would take more memory than any.
            raise _Undecodable(
                f"is a TIFF of tiles of {columns} × {rows} pixels, and a tile holds {MAX_VALUE_IMAGE_PIXELS} pixels "
                "at most: save it with smaller tiles, or in strips"
            )
        kind, offsets_tag, counts_tag = "tile", _TILE_OFFSETS, _TILE_BYTE_COUNTS
        across, down = math.ceil(width / columns), math.ceil(height / rows)
        places = [(rows, (index // across) * rows, (index % across) * columns) for index in range(across * down)]
    else:
        if _STRIP_OFFSETS not in tags:
            raise _Undecodable("is a TIFF without strips or tiles: save it again")
        if codec is not None and _STRIP_BYTE_COUNTS not in tags:
            raise _Undecodable(
                "is a compressed TIFF whose strips do not say where they lie and what they hold: save it again"
            )
        rows_per_strip = min(tags.get(_ROWS_PER_STRIP, (height,))[0], height) or height
        if rows_per_strip < 0:
            raise _Undecodable(f"is a TIFF of strips of {rows_per_strip} rows: save it again")
        kind, offsets_tag, counts_tag, columns = "strip", _STRIP_OFFSETS, _STRIP_BYTE_COUNTS, width
        places = [(min(rows_per_strip, height - top), top, 0) for top in range(0, height, rows_per_strip)]
    offsets = tags[offsets_tag]
    # Without compression, a strip or a tile whose byte count is not given holds the bytes of its numbers.
    counts = tags.get(counts_tag) or tuple(part_rows * columns * item_bytes for part_rows, _, _ in places)
    if min(len(offsets), len(counts)) < len(places):
        given = min(len(offsets), len(counts))
        raise _Undecodable(f"is a TIFF with {given} {kind}s, where it needs {len(places)}: save it again")
    parts = []
    for (part_rows, top, left), offset, count in zip(places, offsets, counts):
        if offset < 0 or count < 0:
            # Of a field type of signed numbers.
            raise _Undecodable(f"is a TIFF whose {kind} at {offset} holds {count} bytes: save it again")
        part = _TiffPart(offset, max(0, min(count, file_size - offset)), count, part_rows, columns, top, left)
        needed = part_rows * columns * item_bytes
        if codec is None and part.held < needed:
            # In the browser's words: cut short only where the file ends inside it, else what its byte count gives.
            raise _Undecodable(
                f"is a TIFF cut short: {count} bytes at {offset}, and it holds {part.held}: save it again"
                if part.held < count
                else f"is a TIFF whose {kind} at byte {offset} holds {part.held} bytes, where it needs {needed}: save "
                "it again"
            )
        if codec is not None and needed > part.held * codec.max_expansion:
            # Before anything is allocated for them.
            raise _Undecodable(
                f"is a TIFF cut short: its {codec.name} {kind} at byte {offset} holds {part.held} bytes, which cannot "
                f"give the {needed} bytes that it must give: save it again"
            )
        parts.append(part)
    part_bytes = places[0][0] * columns * item_bytes  # the first strip or tile gives the most
    if codec is not None and codec is not _DEFLATE_CODEC and part_bytes > _PILLOW_MAX_STRIP_BYTES:
        raise _Undecodable(
            f"is a TIFF whose {codec.name} {kind}s give {part_bytes} bytes each, and Pixano decodes "
            f"{_PILLOW_MAX_STRIP_BYTES} bytes of a {kind} at most: save it in more strips, or in smaller tiles, or "
            "with Deflate"
        )
    reversed_bits = tags.get(_FILL_ORDER, (0,))[0] == _REVERSED_FILL_ORDER
    return _TiffLayout(order, kind, compression, codec, predictor, reversed_bits, parts)


def _too_many_pixels(width: int, height: int) -> str:
    """Why an image of more pixels than a value image holds is not decoded, said after the name of the file."""
    return (
        f"holds {width} × {height} pixels, and a value image holds {MAX_VALUE_IMAGE_PIXELS} pixels at most: save it "
        "as smaller images"
    )


def _decode_tiff(source: Path | bytes, header: ImageHeader, layout: _TiffLayout) -> np.ndarray:
    """Read the numbers of a TIFF's first image, of one channel, from its strips or its tiles, as its header read them.

    Stored as they are, they are read in the byte order of the file. Compressed, libtiff decodes them, under Pillow,
    a band of strips or tiles at a time (`_decoded_bands`): the strips of a band into their rows of the image, the
    tiles into a band of their own, whose tiles are then put in their place, cut at the edges of the image. Its
    predictor and its byte order are undone here, where they lie, as the browser undoes them (`_numbers_into`).

    Args:
        source: The file, or its bytes.
        header: Its header.
        layout: How it stores its numbers, as its header read it (`_tiff_header`).
    """
    assert header.dtype is not None
    with _open(source) as stream:
        if layout.codec is None:
            return _uncompressed_tiff(stream, layout, header)
        # Every pixel is written below; zeros rather than what memory held, were a decoder to leave a byte unwritten.
        pixels = np.zeros((header.height, header.width), dtype=header.dtype)
        file_dtype = header.dtype.newbyteorder(layout.order)
        for band, data in _decoded_bands(stream, layout, file_dtype.itemsize, pixels):
            if layout.kind == "strip":
                # The strips of a band follow one another in the image, each as wide as it.
                top = band[0].top
                _numbers_into(pixels[top : top + len(data)], data, layout, file_dtype)
            else:
                # The tiles of a band are of one size: their numbers are read at once, where libtiff decoded them, then
                # put in their place (`_place_tiles`).
                numbers = (
                    data.view(header.dtype)
                    if data.flags.writeable
                    else np.empty((len(data), band[0].columns), dtype=header.dtype)
                )
                _numbers_into(numbers, data, layout, file_dtype)
                _place_tiles(pixels, numbers, band)
                del numbers
            del data  # before the next band is decoded
    return pixels


def _place_tiles(pixels: np.ndarray, numbers: np.ndarray, band: list[_TiffPart]) -> None:
    """Put the numbers of a band of tiles, one tile after the other in their order, in their place in the image.

    The tiles of a TIFF lie row of tiles after row of tiles, each from left to right, and those of a row of a band are
    put at once, cut at the right and the bottom edges of the image, which only the last tile of a row and the tiles
    of the last row cross: a tile of a few pixels, put alone, would take as long as a large one.
    """
    height, width = pixels.shape
    rows, columns = band[0].rows, band[0].columns
    across = math.ceil(width / columns)
    first = 0
    while first < len(band):
        top, left = band[first].top, band[first].left
        count = min(len(band) - first, across - left // columns)  # the tiles of this row, from this one on
        tiles = numbers[first * rows : (first + count) * rows].reshape(count, rows, columns)
        shown_rows = min(rows, height - top)
        whole = min(count, (width - left) // columns)  # the tiles that lie inside the right edge
        if whole:
            # A view of the image: each of its rows, contiguous, is cut into the rows of the tiles.
            place = pixels[top : top + shown_rows, left : left + whole * columns].reshape(shown_rows, whole, columns)
            place[...] = tiles[:whole, :shown_rows].transpose(1, 0, 2)
        if whole < count:
            # The last tile of the row, which crosses the right edge.
            right = left + whole * columns
            pixels[top : top + shown_rows, right:width] = tiles[whole, :shown_rows, : width - right]
        first += count


def _uncompressed_tiff(stream: io.BufferedIOBase, layout: _TiffLayout, header: ImageHeader) -> np.ndarray:
    """Read the strips or the tiles of a TIFF stored without compression, in the byte order of the file.

    Each holds the bytes of its rows, a tile those of the whole tile (`_tiff_layout`): only those of the image are
    read, into their place.
    """
    assert header.dtype is not None
    width, height = header.width, header.height
    pixels = np.empty((height, width), dtype=header.dtype.newbyteorder(layout.order))
    for part in layout.parts:
        rows, columns = min(part.rows, height - part.top), min(part.columns, width - part.left)
        stream.seek(part.offset)
        if layout.kind == "strip":
            # Its rows follow one another in the image too.
            stream.readinto(memoryview(pixels[part.top : part.top + rows]).cast("B"))
            continue
        numbers = np.frombuffer(stream.read(rows * part.columns * pixels.itemsize), dtype=pixels.dtype)
        pixels[part.top : part.top + rows, part.left : part.left + columns] = numbers.reshape(rows, -1)[:, :columns]
    if pixels.dtype.byteorder not in ("=", "|") and pixels.dtype != header.dtype:
        pixels = pixels.byteswap(inplace=True).view(header.dtype)  # in place: no copy of the image
    return pixels


def _decoded_bands(
    stream: io.BufferedIOBase, layout: _TiffLayout, item_bytes: int, pixels: np.ndarray
) -> Iterator[tuple[list[_TiffPart], np.ndarray]]:
    """The bytes that the data of the compressed strips or tiles gives, a band of them at a time, predictor not undone.

    Each band is a run of strips or tiles, in their order, and its bytes are their rows of bytes, one after the other:
    those of a band of strips are, where libtiff decodes them, the rows of `pixels` that they fill, in the byte order
    of the file. libtiff decodes them, under Pillow, from a copy of the strips or the tiles of a band
    (`_libtiff_band`): it decodes each strip or tile whole, as the browser does, and refuses one that breaks or gives
    fewer bytes than its rows need. A strip or a tile of LZW data that starts as the LZW of the first TIFFs is refused
    before: libtiff reads it, and the browser does not. libtiff reads only the first bytes of data much larger than
    its numbers (`_LIBTIFF_LARGE_DATA`), where the browser reads it whole: such Deflate data is inflated whole by zlib,
    and so is Deflate data that gives more bytes than Pillow decodes (`_PILLOW_MAX_STRIP_BYTES`); LZW or PackBits data
    that libtiff refuses is decoded whole (`_decoded_whole`). Each of them is a band alone (`_bands`).

    Strips or tiles may share their data, at one offset, of the same bytes (`_shared_data`). Such data is decoded
    once, by the first of them, and gives each of the others its first rows of bytes, those that decoding it again
    would give: as many as its own, but for the last strip of an image, which has fewer. A strip or a tile of a later
    band takes them from a copy, kept until the last of them, and these copies take `_SHARED_ROWS_BYTES` at most:
    data whose rows do not fit is decoded again by the next band that holds it, as the model server decodes it for
    each. A small file of many strips that share megabytes of data costs one decoding of them. The bands stay those of
    each strip or tile, and a band that libtiff refuses is said as before (`_band_refused`).
    """

    def decoded(band: list[_TiffPart], parts: list[_TiffPart], inflated: bool, into: np.ndarray | None) -> np.ndarray:
        # The rows of bytes of `parts`, the strips or the tiles of `band` whose data is decoded, into `into` if given.
        if inflated:
            # zlib inflates it as libtiff would, and its Adler-32 is read wherever it lies.
            return _decoded_whole(stream, layout, parts[0], item_bytes)
        data = _libtiff_band(stream, layout, parts, item_bytes, into)
        if data is not None:
            return data
        if len(band) == 1 and _libtiff_reads_in_part(band[0], item_bytes):
            # libtiff gives the bytes of the data that it reads, as the browser does from the whole data: only what it
            # refuses is decoded here.
            return _decoded_whole(stream, layout, band[0], item_bytes)
        raise _band_refused(layout, band)

    holders = _shared_data(layout)  # of each data that several hold, how many of those still to come hold it
    kept: dict[tuple[int, int], np.ndarray] = {}  # the rows of bytes of such data, for those of later bands
    kept_bytes = 0
    for band, inflated in _bands(layout, item_bytes):
        into = None
        if layout.kind == "strip":
            # A band of strips is decoded into the rows of the image that it fills; one of tiles apart.
            into = pixels[band[0].top : band[0].top + sum(part.rows for part in band)].view(np.uint8)
        keys = [(part.offset, part.held) for part in band] if holders else []
        if not any(key in holders for key in keys):
            yield band, decoded(band, band, inflated, into)
            continue
        tops = list(itertools.accumulate((part.rows for part in band), initial=0))  # where each lies in the band
        # Of each data that no copy holds, the first strip or tile of the band that holds it, which decodes it.
        firsts: dict[tuple[int, int], int] = {}
        for index, key in enumerate(keys):
            if key not in kept:
                firsts.setdefault(key, index)
        if len(firsts) == len(band):
            data = decoded(band, band, inflated, into)
        else:
            data = np.empty((tops[-1], band[0].columns * item_bytes), dtype=np.uint8) if into is None else into
            new = [band[index] for index in firsts.values()]
            given = decoded(band, new, inflated, None) if new else data  # the rows of `new`, one after the other
            given_tops = dict(zip(firsts, itertools.accumulate((part.rows for part in new), initial=0)))
            for index, (part, key) in enumerate(zip(band, keys)):
                if key in kept:
                    source = kept[key]
                elif firsts[key] == index:
                    source = given[given_tops[key] :]
                else:
                    source = data[tops[firsts[key]] :]  # its first in the band, whose rows are in place
                data[tops[index] : tops[index] + part.rows] = source[: part.rows]
        # The rows that strips or tiles of later bands take are copied before the predictor is undone where they lie.
        for key in keys:
            if key in holders:
                holders[key] -= 1
        for index, key in enumerate(keys):
            if key not in holders:
                continue  # held by none still to come
            if not holders[key]:
                del holders[key]
                if key in kept:
                    kept_bytes -= kept.pop(key).nbytes
            elif key not in kept and kept_bytes + data[tops[index] : tops[index + 1]].nbytes <= _SHARED_ROWS_BYTES:
                kept[key] = data[tops[index] : tops[index + 1]].copy()
                kept_bytes += kept[key].nbytes
        yield band, data


def _shared_data(layout: _TiffLayout) -> Counter[tuple[int, int]]:
    """Of each data that several strips or tiles of a TIFF hold, at one offset, of the same bytes, how many hold it.

    Writers store each strip or tile apart, at an offset of its own: then none is shared, found without counting them.
    """
    if len({part.offset for part in layout.parts}) == len(layout.parts):
        return Counter()
    holders = Counter((part.offset, part.held) for part in layout.parts)
    return Counter({key: count for key, count in holders.items() if count > 1})


def _bands(layout: _TiffLayout, item_bytes: int) -> Iterator[tuple[list[_TiffPart], bool]]:
    """The bands of the compressed strips or tiles of a TIFF, in their order, each with whether zlib inflates it whole.

    A band is a run of strips or tiles that libtiff decodes from one copy, which give `_LIBTIFF_BAND_BYTES` and hold as
    many at most. A strip or a tile of which libtiff reads only the first bytes (`_libtiff_reads_in_part`) is a band
    alone, and so is one of Deflate data that gives more bytes than Pillow decodes (`_PILLOW_MAX_STRIP_BYTES`): zlib
    inflates such Deflate data whole.
    """
    band: list[_TiffPart] = []
    band_bytes = band_held = 0
    for part in layout.parts:
        part_bytes = part.rows * part.columns * item_bytes
        large = _libtiff_reads_in_part(part, item_bytes)
        inflated = layout.codec is _DEFLATE_CODEC and (large or part_bytes > _PILLOW_MAX_STRIP_BYTES)
        full = band_bytes + part_bytes > _LIBTIFF_BAND_BYTES or band_held + part.held > _LIBTIFF_BAND_BYTES
        if band and (large or inflated or full):
            yield band, False
            band, band_bytes, band_held = [], 0, 0
        if large or inflated:
            yield [part], inflated
        else:
            band.append(part)
            band_bytes += part_bytes
            band_held += part.held
    if band:
        yield band, False


def _libtiff_reads_in_part(part: _TiffPart, item_bytes: int) -> bool:
    """Whether libtiff reads only the first bytes of the data of a strip or a tile, alone in a copy of strips.

    Of data of more than 1 MiB, libtiff reads 10 times the bytes of a strip or a tile, and 4096 more, at most
    (`TIFFFillStrip`): the bytes of the strips of a copy, all as long as the first, those of this part at least.
    """
    part_bytes = part.rows * part.columns * item_bytes
    return part.held > _LIBTIFF_LARGE_DATA and (part.held - _LIBTIFF_DATA_MARGIN) // _LIBTIFF_DATA_GROWTH > part_bytes


def _part_data(layout: _TiffLayout, part: _TiffPart, data: bytes) -> bytes:
    """The data of a strip or a tile, as libtiff decodes it: its bits reversed in each byte when its FillOrder says so.

    Raises:
        _Undecodable: It is LZW data that starts as the LZW of the first TIFFs, before TIFF 5.0, which libtiff reads
            and no reader of value images does.
    """
    if layout.reversed_bits:
        data = data.translate(_REVERSED_BITS)
    if layout.compression == _LZW and len(data) > 1 and data[0] == _OLD_LZW_FIRST_BYTE and data[1] & _OLD_LZW_FLAG:
        raise _Undecodable(
            f"is a TIFF whose LZW {layout.kind} at byte {part.offset} cannot be decoded: it holds the LZW codes of "
            "the first TIFFs, which Pixano does not read: save it again with LZW or Deflate"
        )
    return data


def _check_lzw_heads(layout: _TiffLayout, band: list[_TiffPart], data: memoryview, starts: list[int]) -> None:
    """Check the first bytes of the LZW strips or tiles of a band, whose data `data` holds from `starts`, at once.

    Raises:
        _Undecodable: One of them starts as the LZW of the first TIFFs (`_part_data`), before libtiff reads it.
    """
    held = np.fromiter((part.held for part in band), dtype=np.int64, count=len(band))
    at = np.asarray(starts, dtype=np.int64)[held >= _OLD_LZW_HEAD_BYTES]
    view = np.frombuffer(data, dtype=np.uint8)
    first, second = view[at], view[at + 1]
    del view  # `data` is released after the check: no array may still hold it
    if layout.reversed_bits:
        first, second = _REVERSED_BITS_ARRAY[first], _REVERSED_BITS_ARRAY[second]
    old = np.flatnonzero((first == _OLD_LZW_FIRST_BYTE) & (second & _OLD_LZW_FLAG == _OLD_LZW_FLAG))
    if len(old):
        # The first of them, said as `_part_data` says it.
        part = [part for part in band if part.held >= _OLD_LZW_HEAD_BYTES][old[0]]
        start = int(at[old[0]])
        _part_data(layout, part, data[start : start + _OLD_LZW_HEAD_BYTES].tobytes())


def _libtiff_band(
    stream: io.BufferedIOBase,
    layout: _TiffLayout,
    band: list[_TiffPart],
    item_bytes: int,
    into: np.ndarray | None = None,
) -> np.ndarray | None:
    """Decode strips or tiles of a TIFF with libtiff, under Pillow, and give their rows of bytes, one after the other.

    libtiff decodes a copy (`_libtiff_copy`), in which each of them is a strip of one sample of 8 bits per pixel, a
    row of bytes for each of its rows: libtiff decodes its data, reversing its bits first when its FillOrder says so,
    as in the file, and gives the bytes as they are. The copy holds the data of each, the bytes that its byte count
    gives, cut at the end of the file, or the first bytes of it that libtiff reads where it reads only these
    (`_libtiff_reads_in_part`), and nothing else of the file: no predictor, no orientation, no type of numbers. A
    predictor is undone after it, as the browser undoes it, and Pillow, which has no mode for most types of DATA-62,
    decodes 8 bits. Pillow decodes the copy into the array that it gives, `into` when it is given, without its limit
    on the size of an image (`MAX_VALUE_IMAGE_PIXELS` is checked before), and without changing it for the other
    threads of the process.

    Returns:
        Their rows of bytes; None when libtiff refuses the data of one of them: it breaks, or gives fewer bytes than
        its rows need, of the bytes that libtiff reads of it.

    Raises:
        _Undecodable: One of them holds the LZW of the first TIFFs (`_check_lzw_heads`), or the file was cut short
            while it was read.
    """
    import PIL.Image
    import PIL.TiffImagePlugin

    assert layout.codec is not None
    rows, row_bytes = sum(part.rows for part in band), band[0].columns * item_bytes
    # Of a strip or a tile alone of data far larger than its numbers, the copy holds only the bytes that libtiff reads.
    held = [part.held for part in band]
    if len(band) == 1 and _libtiff_reads_in_part(band[0], item_bytes):
        held = [_LIBTIFF_DATA_GROWTH * rows * row_bytes + _LIBTIFF_DATA_MARGIN]
    starts = list(itertools.accumulate(held[:-1], initial=0))
    head = _libtiff_copy(
        {
            _IMAGE_WIDTH: (_LONG, (row_bytes,)),
            _IMAGE_LENGTH: (_LONG, (rows,)),
            _BITS_PER_SAMPLE: (_SHORT, (_COPY_BITS,)),
            _COMPRESSION: (_SHORT, (layout.compression,)),
            _PHOTOMETRIC: (_SHORT, (_MIN_IS_BLACK,)),
            _FILL_ORDER: (_SHORT, (_REVERSED_FILL_ORDER if layout.reversed_bits else 1,)),
            _SAMPLES_PER_PIXEL: (_SHORT, (1,)),
            _ROWS_PER_STRIP: (_LONG, (band[0].rows,)),
            # One strip after the other, from the start of their data.
            _STRIP_OFFSETS: (_LONG8, tuple(starts)),
            _STRIP_BYTE_COUNTS: (_LONG8, tuple(held)),
        }
    )
    # The data is read into the copy itself, which Pillow hands to libtiff as it is: no other copy of it is made.
    copy = io.BytesIO(head)
    copy.seek(len(head) + starts[-1] + held[-1] - 1)
    copy.write(b"\0")  # its size, the data of the strips or the tiles still to come
    # Strips or tiles that follow one another in the file, as writers store them, are read at once.
    following = all(part.offset + part.held == after.offset for part, after in zip(band, band[1:]))
    with copy.getbuffer() as view:
        for part, start, size in [(band[0], 0, starts[-1] + held[-1])] if following else zip(band, starts, held):
            stream.seek(part.offset)
            if stream.readinto(view[len(head) + start : len(head) + start + size]) != size:
                # The file was cut short since its header was read.
                raise _Undecodable("is a TIFF cut short while it was read: save it again")
        if layout.compression == _LZW:
            _check_lzw_heads(layout, band, view[len(head) :], starts)
    copy.seek(0)
    decoded = np.zeros((rows, row_bytes), dtype=np.uint8) if into is None else into
    try:
        image = PIL.TiffImagePlugin.TiffImageFile(copy)
        # An image that maps `decoded`, so that libtiff decodes into it. Given an image, `load` neither allocates one
        # nor checks Pillow's limit on the size of an image, which it checks only when it allocates it.
        target = PIL.Image.frombuffer("L", (row_bytes, rows), decoded, "raw", "L", 0, 1)
        image.im = target.im
        image.load()
    except OSError:
        # libtiff breaks in a strip or a tile, or it gives fewer bytes than the rows need, and Pillow says no more.
        return None
    # Had Pillow decoded into another image of its own, its bytes are taken from it.
    return decoded if image.im is target.im else np.asarray(image).reshape(rows, row_bytes)


def _band_refused(layout: _TiffLayout, band: list[_TiffPart]) -> _Undecodable:
    """Why a band of strips or tiles of a TIFF is not decoded, once libtiff refuses the data of one of them.

    Where the file ends before the bytes that the byte count of one of them says, it is cut short, as the browser says
    it, and the first of them is named; else its data is damaged.
    """
    assert layout.codec is not None
    cut = next((part for part in band if part.held < part.byte_count), None)
    if cut is not None:
        return _Undecodable(
            f"is a TIFF cut short: its {layout.codec.name} {layout.kind} at byte {cut.offset} holds {cut.held} of its "
            f"{cut.byte_count} bytes, which do not give the bytes that its rows need: save it again"
        )
    return _Undecodable(
        f"is a TIFF whose {layout.codec.name} data cannot be decoded, so the file is damaged: save it again"
    )


def _libtiff_copy(entries: dict[int, tuple[int, tuple[int, ...]]]) -> bytes:
    """The start of a little-endian BigTIFF of one image of these entries, whose strips follow it.

    Each entry is a field type and its values. The header, the image and the values that its entries do not hold
    come first, then the data of the strips, which their offsets give from the start of that data: they are moved
    past what comes first.
    """

    def outside(size: int) -> int:
        # The bytes of values that the field of their entry does not hold, which start on a word, as TIFF says.
        return 0 if size <= _BIGTIFF_FIELD_BYTES else size + size % 2

    def packed(field_type: int, values: tuple[int, ...]) -> bytes:
        return struct.pack(f"<{len(values)}{_TIFF_FIELD_FORMATS[field_type]}", *values)

    tags = sorted(entries)
    table = _BIGTIFF_OFFSET.size + len(tags) * (_BIGTIFF_ENTRY.size + _BIGTIFF_FIELD_BYTES) + _BIGTIFF_OFFSET.size
    first = len(_LITTLE_ENDIAN_BIGTIFF) + _BIGTIFF_OFFSET.size  # where the image lies
    at = first + table  # where the values that the fields do not hold lie
    shift = at + sum(outside(len(packed(*entries[tag]))) for tag in tags)
    fields, values = [_BIGTIFF_OFFSET.pack(len(tags))], []
    for tag in tags:
        field_type, numbers = entries[tag]
        if tag == _STRIP_OFFSETS:
            numbers = tuple(offset + shift for offset in numbers)
        raw = packed(field_type, numbers)
        if outside(len(raw)):
            field = _BIGTIFF_OFFSET.pack(at)
            values.append(raw.ljust(outside(len(raw)), b"\0"))
            at += outside(len(raw))
        else:
            field = raw.ljust(_BIGTIFF_FIELD_BYTES, b"\0")
        fields.append(_BIGTIFF_ENTRY.pack(tag, field_type, len(numbers)) + field)
    fields.append(_BIGTIFF_OFFSET.pack(0))  # no other image
    return b"".join([_LITTLE_ENDIAN_BIGTIFF, _BIGTIFF_OFFSET.pack(first), *fields, *values])


def _numbers_into(out: np.ndarray, data: np.ndarray, layout: _TiffLayout, file_dtype: np.dtype) -> None:
    """Put the numbers of rows of strips or tiles, from the rows of bytes that their data gives, predictor undone.

    As libtiff undoes it, row by row (`horAcc`, `fpAcc`, `tif_predict.c`), and the browser
    (`undoHorizontalDifferencing`, `undoFloatingPointPredictor`): each number of a row was written, as a whole number
    of its size, less the one before it; or, of floating-point numbers, the row holds the most significant byte of
    each number, then the next byte of each, and so on, each byte written less the byte before it. The bytes may be
    those of `out` itself, which libtiff decoded into: the numbers are then read where they lie, and only the bytes
    of `_PLANE_ROWS_BYTES` or so are copied at a time.

    Args:
        out: Where they go: rows of numbers, of their type in the byte order of this machine, one after the other.
        data: Their rows of bytes, as many as the rows of `out`: written over when it can be, as nothing needs it.
        layout: How the TIFF stores them.
        file_dtype: Their type, in the byte order of the file.
    """
    size = file_dtype.itemsize
    in_place = np.may_share_memory(out, data)
    if layout.predictor == _FLOATING_POINT_PREDICTOR:
        sums = np.cumsum(data, axis=1, dtype=np.uint8, out=data if data.flags.writeable else None)
        numbers = out.view(np.uint8).reshape(len(out), -1, size)
        step = max(1, _PLANE_ROWS_BYTES // sums.shape[1])
        for top in range(0, len(sums), step):
            planes = sums[top : top + step].reshape(-1, size, numbers.shape[1])
            if in_place:
                planes = planes.copy()  # the bytes of these rows, which their numbers write over
            for plane in range(size):
                # The most significant byte first, which a number of this machine holds last when it is little-endian.
                numbers[top : top + step, :, size - 1 - plane if np.little_endian else plane] = planes[:, plane]
        return
    whole = np.dtype(f"u{size}")
    if in_place:
        if file_dtype != out.dtype:
            # Numbers of the other byte order than this machine's: their bytes are swapped where they lie.
            out.view(whole.newbyteorder(layout.order)).byteswap(inplace=True)
        if layout.predictor == _HORIZONTAL_PREDICTOR:
            # Modulo 2 ** bits, as whole numbers of their size wrap: summed in their type, which numpy would widen.
            np.cumsum(out.view(whole), axis=1, dtype=whole, out=out.view(whole))
    elif layout.predictor == _HORIZONTAL_PREDICTOR:
        np.cumsum(data.view(whole.newbyteorder(layout.order)), axis=1, dtype=whole, out=out.view(whole))
    else:
        out[...] = data.view(file_dtype)


def _decoded_whole(stream: io.BufferedIOBase, layout: _TiffLayout, part: _TiffPart, item_bytes: int) -> np.ndarray:
    """Decode the whole data of a strip or a tile as libtiff decodes it, where libtiff reads only its first bytes.

    libtiff reads of data of more than 1 MiB only 10 times the bytes that it gives and 4096 more
    (`_LIBTIFF_LARGE_DATA`); the browser reads it whole. zlib inflates Deflate data, as libtiff has it do, in one call
    that asks for the bytes of the rows: it reads on past them only through the end of the Deflate data and its
    Adler-32 (`decompress`). LZW and PackBits data is decoded as libtiff and the browser decode it (`_lzw_decoded`,
    `_unpacked`): each stops once it has the bytes.

    Returns:
        Its rows of bytes.
    """
    assert layout.codec is not None
    stream.seek(part.offset)
    data = _part_data(layout, part, stream.read(part.held))
    needed = part.rows * part.columns * item_bytes
    where = f"{layout.codec.name} {layout.kind} at byte {part.offset}"
    if layout.compression == _PACKBITS:
        decoded, given = _unpacked(data, needed)
    elif layout.compression == _LZW:
        decoded, given = _lzw_decoded(data, needed, where)
    else:
        try:
            decoded = zlib.decompressobj().decompress(data, needed)
        except zlib.error as error:
            raise _Undecodable(
                f"is a TIFF whose {where} cannot be decoded ({error}), so the file is damaged: save it again"
            ) from None
        given = len(decoded)
    if given < needed:
        raise _Undecodable(
            f"is a TIFF cut short: its {where} gives {given} bytes, where it must give {needed}: save it again"
        )
    return np.frombuffer(decoded, dtype=np.uint8).reshape(part.rows, -1)


def _unpacked(data: bytes, needed: int) -> tuple[bytes, int]:
    """Decode PackBits data, as libtiff decodes it (`PackBitsDecode`): it stops once it has `needed` bytes.

    Each signed header byte n is followed by n + 1 bytes to copy when n is 0 or more, or by one byte to repeat 1 - n
    times; -128 stands for nothing, and a run of them is skipped at once (`_PACKBITS_NO_OPERATIONS`), as the model
    server skips it. A run longer than the bytes left gives its first bytes.

    Returns:
        The bytes, and how many of them the data gives: fewer than `needed` when it ends before.
    """
    decoded = bytearray(needed)
    given = at = 0
    while given < needed:
        no_operations = _PACKBITS_NO_OPERATIONS.match(data, at)
        assert no_operations is not None  # it matches no byte too
        at = no_operations.end()
        if at == len(data):
            break
        header = data[at] - 256 if data[at] > _PACKBITS_MAX_LITERAL else data[at]
        at += 1
        count = min(1 - header if header < 0 else header + 1, needed - given)
        if header < 0:
            if at == len(data):
                break
            decoded[given : given + count] = data[at : at + 1] * count
            at += 1
        else:
            if at + count > len(data):
                break
            decoded[given : given + count] = data[at : at + count]
            at += count
        given += count
    return bytes(decoded), given


def _lzw_decoded(data: bytes, needed: int, where: str) -> tuple[bytes, int]:
    """Decode LZW data as libtiff writes it and reads it (`LZWDecode`, `tif_lzw.c`), and as the browser does.

    Codes of 9 to 12 bits, the most significant bit first, each one bit longer once the table holds one string less
    than the largest code of their length. The data starts by clearing its table, and ends with the end code, or once
    it gives `needed` bytes, in the middle of a string too. Codes that clear the table give nothing, and a run of them
    that starts at a byte is skipped at once (`_LZW_CLEAR_RUNS`): data of 2 MiB of them decodes in milliseconds.

    Returns:
        The bytes, and how many of them the data gives: fewer than `needed` when it ends before.

    Raises:
        _Undecodable: The data does not start by clearing its table, or uses a code not yet in its table or past its
            full table.
    """
    decoded = bytearray(needed)
    # Of each string of the table, where `decoded` holds it, and its length.
    starts, lengths = [0] * _LZW_TABLE_SIZE, [0] * _LZW_TABLE_SIZE
    bits_held, position = len(data) * 8, 0

    def code_of(width: int) -> int | None:
        nonlocal position
        if position + width > bits_held:
            return None
        at, shift = divmod(position, 8)
        position += width
        word = int.from_bytes(data[at : at + 3].ljust(3, b"\0"), "big")  # 24 bits hold a code at any shift
        return (word >> (24 - shift - width)) & ((1 << width) - 1)

    def undecodable(why: str) -> _Undecodable:
        return _Undecodable(f"is a TIFF whose {where} cannot be decoded: {why}, so the file is damaged: save it again")

    next_code, width, given = _LZW_FIRST_STRING, _LZW_MIN_BITS, 0
    previous_start = previous_length = 0  # the string of the code before; none until the data clears its table
    while given < needed:
        code = code_of(width)
        if code == _LZW_CLEAR:
            next_code, width = _LZW_FIRST_STRING, _LZW_MIN_BITS
            while code == _LZW_CLEAR:
                if position % 8 == 0:
                    # The next code starts at a byte: the codes that clear the table from it are skipped at once.
                    clears = _LZW_CLEAR_RUNS.match(data, position // 8)
                    assert clears is not None  # it matches no byte too
                    position = clears.end() * 8
                code = code_of(width)
            if code is None or code == _LZW_END:
                break
            if code > _LZW_END:
                raise undecodable(f"it uses the code {code} after a clear")
            previous_start, previous_length = given, 1
            decoded[given] = code
            given += 1
            continue
        if code is None or code == _LZW_END:
            break
        if previous_length == 0:
            raise undecodable(f"it starts with the code {code}, where it must clear its table")
        if code > next_code:
            raise undecodable(f"it uses the code {code}, not yet in its table")
        if next_code == _LZW_LIBTIFF_TABLE_SIZE:
            raise undecodable(f"it uses the code {code} past its full table, which it must clear")
        # The new string is the previous one and the first byte of this one. Past the table, libtiff counts the
        # strings that no code reaches.
        if next_code < _LZW_TABLE_SIZE:
            starts[next_code], lengths[next_code] = previous_start, previous_length + 1
        next_code += 1
        if next_code == (1 << width) - 1 and width < _LZW_MAX_BITS:
            width += 1
        start = given
        if code < _LZW_CLEAR:
            decoded[given] = code
            given += 1
        else:
            end, source = min(given + lengths[code], needed), starts[code]
            # The string of the code just added ends with its own first byte, which the copy writes first: it is
            # copied byte by byte where it reaches the bytes that it writes.
            while given < end:
                count = min(end - given, given - source)
                decoded[given : given + count] = decoded[source : source + count]
                given, source = given + count, source + count
        previous_start, previous_length = start, given - start
    return bytes(decoded), given


# ---------------------------------------------------------------------------
# Other formats, and helpers
# ---------------------------------------------------------------------------


def _pillow_header(source: Path | bytes, name: str) -> ImageHeader:
    import PIL.Image

    try:
        with PIL.Image.open(io.BytesIO(source) if isinstance(source, bytes) else source) as image:
            return ImageHeader(
                format=str(image.format or ""), width=image.width, height=image.height, channels=len(image.getbands())
            )
    except PIL.UnidentifiedImageError:
        raise ImageFileError(f"'{name}' is not an image of a format that Pixano reads") from None
    except Exception as error:
        raise ImageFileError(f"'{name}' cannot be read as an image: {error}") from None


def _open(source: Path | bytes) -> io.BufferedIOBase:
    return io.BytesIO(source) if isinstance(source, bytes) else source.open("rb")


def _name_of(source: Path | bytes) -> str:
    return source.name if isinstance(source, Path) else "the image"
