# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The files of value images: their header, their pixels, and which images are value images (IO-142, DATA-64)."""

import io
import itertools
import math
import re
import shutil
import struct
import time
import warnings
import zlib
from collections.abc import Callable
from pathlib import Path

import numpy as np
import PIL.Image
import pytest

from pixano.datasets import value_images
from pixano.datasets.value_images import (
    ImageFileError,
    NotAnImageError,
    decode,
    is_npy,
    read_header,
    with_data_checked,
)
from tests.assets.sample_data.metadata import IMAGE_JPG_ASSET_URL
from tests.datasets._value_image_files import (
    BYTE_ORDERS,
    PIXEL_TYPES,
    deflated,
    lzw_compressed,
    old_lzw_compressed,
    packed_bits,
    peak_allocation,
    pixels_of,
    png_chunk,
    png_image_data,
    png_rows,
    rewrite_png,
    save_npy,
    write_entries,
    write_interlaced_png,
    write_npy_header,
    write_png_reaching_past_its_window,
    write_tiff,
    write_turned_tiff,
    zlib_with_its_end_apart,
)


# The start of the refusal of a .npy whose header gives a negative axis, and of one whose header does not
# parse, whose reason the version of Python words.
_NEGATIVE = "cannot be read as an image: its header gives the shape (-5, 7), and an axis has no negative length"
_UNPARSED = "cannot be read as an image: "

# TIFFs where 0 is white that libtiff wrote, each of `pixels_of(dtype, 17, 19)` of the type that its name
# gives (tests/assets/value_images/tiff/README.md): of 8 bits in strips and in tiles, with each compression,
# and of other types with a predictor or none.
_WHITE_TIFFS = Path(__file__).parents[1] / "assets" / "value_images" / "tiff"
_WHITE_8_BIT = [
    f"white_{dtype}_{compression}_{layout}.tif"
    for dtype in ("uint8", "int8")
    for compression in ("lzw", "lzw2", "zip", "packbits")
    for layout in ("strips", "tiles")
]
_WHITE_OF_MORE_BITS = [
    "white_uint16_lzw2_tiles.tif",
    "white_int16_zip_strips.tif",
    "white_int32_packbits_tiles.tif",
    "white_float32_lzw3_strips.tif",
    "white_float64_zip_tiles.tif",
]


# The Adler-32 of the bytes that zlib data inflates to, after its Deflate data.
_ADLER_32_BYTES = 4
# The length of a chunk of a PNG, before its type; the CRC of its IHDR chunk, after the signature, the length and the
# type of the chunk, and its 13 bytes.
_PNG_CHUNK_LENGTH_BYTES = 4
_PNG_IHDR_CRC_AT = 8 + 8 + 13
# The first bytes of a PNG; where the type of its IHDR chunk lies, after them and the length of the chunk; and the
# methods of compression, of filter and of interlace, the last fields of the chunk.
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_PNG_IHDR_TYPE_AT = 8 + 4
_PNG_IHDR_COMPRESSION_AT, _PNG_IHDR_FILTER_AT, _PNG_IHDR_INTERLACE_AT = 26, 27, 28


def _cut_short(given: int, rows: int) -> str:
    """Why a PNG whose image data gives `given` of its rows is not decoded, said after the name of the file."""
    return f"is a PNG cut short, whose image data gives {given} of its {rows} rows: save it again"


def _breaks(rows: int, why: str) -> str:
    """Why a PNG whose image data breaks before its rows is not decoded, said after the name of the file."""
    return f"is a PNG whose image data breaks before it gives its {rows} rows ({why}): save it again"


def _breaks_at_the_end(rows: int, why: str) -> str:
    """Why a PNG whose image data breaks once it gave its rows is not decoded, said after the name of the file."""
    return f"is a PNG whose image data breaks at the end of its {rows} rows ({why}): save it again"


# Why a PNG whose Adler-32 is not the checksum of the bytes of its image data is not decoded, as the browser says it.
_WRONG_ADLER_32 = (
    "is a PNG whose image data cannot be decoded: its Adler-32 checksum does not match the bytes that it gives, so "
    "the file is damaged: save it again"
)


def _with_a_wrong_adler_32(data: bytes) -> bytes:
    """zlib data whose Adler-32, its last 4 bytes, is not the checksum of the bytes that it gives."""
    return data[:-1] + bytes([data[-1] ^ 0xFF])


def _damaged(compression: str) -> str:
    """Why a TIFF whose strip or tile libtiff does not decode is not decoded, said after the name of the file."""
    return f"is a TIFF whose {compression} data cannot be decoded, so the file is damaged: save it again"


def _other_compression(name: str) -> str:
    """Why a TIFF of a compression that no reader of value images decodes is not decoded, said after its name."""
    return (
        f"is a TIFF compressed with {name}, which cannot be decoded: save it without compression, or with LZW, "
        "Deflate or PackBits"
    )


# Why a value image of 16385 × 16385 pixels, more than `MAX_VALUE_IMAGE_PIXELS`, is not decoded.
_TOO_MANY_PIXELS = (
    "holds 16385 × 16385 pixels, and a value image holds 268435456 pixels at most: save it as smaller images"
)

# The compressions of TIFF that every reader of value images decodes, by number, with what writes their data here,
# and their names in the ids of the tests: LZW, Deflate under its two numbers, and PackBits.
_ENCODERS = {5: lzw_compressed, 8: zlib.compress, 32946: zlib.compress, 32773: packed_bits}
_CODECS = ["lzw", "deflate", "old-deflate", "packbits"]

# More bytes of the data of a strip than libtiff reads of a strip of a few hundred bytes: of data of more than 1 MiB,
# it reads 10 times the bytes of the strip, and 4096 more (`TIFFFillStrip`).
_MORE_THAN_LIBTIFF_READS = 1 << 20
# A Deflate block that is not the last, stored, of no byte, after data flushed to a byte: its header, then its length
# and the complement of its length.
_EMPTY_STORED_BLOCK = b"\x00\x00\x00\xff\xff"


def _deflated_after_empty_blocks(data: bytes, size: int) -> bytes:
    """zlib data of these bytes, whose last block and Adler-32 follow `size` bytes of empty blocks, which give none."""
    deflater = zlib.compressobj()
    head = deflater.compress(data) + deflater.flush(zlib.Z_SYNC_FLUSH)
    return head + _EMPTY_STORED_BLOCK * (size // len(_EMPTY_STORED_BLOCK)) + deflater.flush(zlib.Z_FINISH)


# Eight codes that clear the LZW table, of 9 bits each, in 9 bytes: a writer may leave megabytes of them.
_EIGHT_LZW_CLEARS = int("100000000" * 8, 2).to_bytes(9, "big")
# 2 MiB of them, which give no byte, far more than libtiff reads of a strip of a few bytes.
_LZW_CLEARS_OF_2_MIB = _EIGHT_LZW_CLEARS * (2 * _MORE_THAN_LIBTIFF_READS // len(_EIGHT_LZW_CLEARS))


def _numbers_of_shared_data(pixels: np.ndarray, data_of: list[int], layout: dict) -> np.ndarray:
    """The numbers of a TIFF whose strips or tiles hold the data of others (`write_tiff`): each gives the first
    numbers of the one whose data it holds, a strip as many rows as it has, a tile cut at the edges of the image."""
    height, width = pixels.shape
    numbers = np.empty_like(pixels)
    if "tile" not in layout:
        rows = layout["rows_per_strip"]
        for index, held in enumerate(data_of):
            shown = min(rows, height - index * rows)
            numbers[index * rows : index * rows + shown] = pixels[held * rows : held * rows + shown]
        return numbers
    columns, rows = layout["tile"]
    across = math.ceil(width / columns)
    padded = np.zeros((math.ceil(height / rows) * rows, across * columns), dtype=pixels.dtype)
    padded[:height, :width] = pixels
    for index, held in enumerate(data_of):
        (top, left), (held_top, held_left) = (divmod(part, across) for part in (index, held))
        top, left, held_top, held_left = top * rows, left * columns, held_top * rows, held_left * columns
        shown_rows, shown_columns = min(rows, height - top), min(columns, width - left)
        tile = padded[held_top : held_top + rows, held_left : held_left + columns]
        numbers[top : top + shown_rows, left : left + shown_columns] = tile[:shown_rows, :shown_columns]
    return numbers


def _every_other_shares(count: int) -> list[int]:
    """Of each of `count` strips or tiles, the one whose data it holds (`write_tiff`): every other one holds the data
    of one of the first three, in its band or in one before it."""
    return [index % 3 if index % 2 else index for index in range(count)]


# Strips or tiles that share their data (`_every_other_shares`): of data that libtiff decodes whole, or of which it
# reads only the first bytes, each of them then a band alone, in bands of all of them or of a few.
_SHARING_ENCODERS = pytest.mark.parametrize(
    ("compression", "encode"),
    [
        (5, lzw_compressed),
        (8, zlib.compress),
        (32773, packed_bits),
        (5, lambda numbers: _LZW_CLEARS_OF_2_MIB + lzw_compressed(numbers)),
        (8, lambda numbers: _deflated_after_empty_blocks(numbers, 2 * _MORE_THAN_LIBTIFF_READS)),
        (32773, lambda numbers: b"\x80" * 2 * _MORE_THAN_LIBTIFF_READS + packed_bits(numbers)),
    ],
    ids=[
        "lzw",
        "deflate",
        "packbits",
        "lzw-of-2-mib-of-clear-codes",
        "deflate-of-2-mib-of-empty-blocks",
        "packbits-of-2-mib-of-no-operations",
    ],
)
_SHARING_LAYOUTS = pytest.mark.parametrize(
    ("layout", "height", "count"),
    [({"rows_per_strip": 2}, 19, 10), ({"tile": (16, 16)}, 37, 9)],
    ids=["strips-the-last-of-fewer-rows", "tiles"],
)
_SHARING_BANDS = pytest.mark.parametrize("band_bytes", [None, 1100], ids=["one-band", "bands-of-a-few"])


def _parts_of(path: Path) -> tuple[int, ...]:
    """The offsets of the strips or the tiles of a TIFF that Pillow opens."""
    with PIL.Image.open(path) as image:
        return tuple(image.tag_v2.get(273) or image.tag_v2[324])


def _byte_counts_of(path: Path) -> tuple[int, ...]:
    """The byte counts of the strips or the tiles of a TIFF that Pillow opens."""
    with PIL.Image.open(path) as image:
        return tuple(image.tag_v2.get(279) or image.tag_v2[325])


def _short(value: int, order: str = "<") -> tuple[int, int, bytes]:
    """An entry of a TIFF tag of one SHORT number, for `write_entries`, in the byte order of its file."""
    return 3, 1, struct.pack(order + "H", value)


# An offset past the end of any file of these tests.
_PAST_THE_END = struct.pack("<I", 2**32 - 2)
# Orientation entries that libtiff ignores, with a warning: the image keeps the orientation 1
# (TIFFReadDirEntryShort, _TIFFVSetField). Each is for `write_entries`, in a little-endian classic TIFF.
_IGNORED_ORIENTATIONS = {
    "3-numbers-past-the-end": (3, 3, _PAST_THE_END),
    "2-numbers": (3, 2, struct.pack("<HH", 3, 3)),
    "no-number": (3, 0, b""),
    "0": _short(0),
    "9": _short(9),
    "3-plus-65536": (4, 1, struct.pack("<I", 3 + 65536)),
    "minus-3": (8, 1, struct.pack("<h", -3)),
    "an-offset": (13, 1, struct.pack("<I", 3)),
    "a-text": (2, 2, b"3\0"),
    "a-float": (11, 1, struct.pack("<f", 3.0)),
    "8-bytes-past-the-end": (16, 1, _PAST_THE_END),
}
# Orientation entries of the orientation 3 that libtiff reads, of other types than SHORT.
_READ_ORIENTATIONS = {
    "byte": (1, 1, struct.pack("<B", 3)),
    "signed-byte": (6, 1, struct.pack("<b", 3)),
    "signed-short": (8, 1, struct.pack("<h", 3)),
    "long": (4, 1, struct.pack("<I", 3)),
    "signed-long": (9, 1, struct.pack("<i", 3)),
}
_ORIENTATIONS = _IGNORED_ORIENTATIONS | _READ_ORIENTATIONS


def _sources(path: Path) -> list[Path | bytes]:
    return [path, path.read_bytes()]


def _npy_of(array: np.ndarray, version: tuple[int, int] = (1, 0)) -> bytes:
    """The bytes of a `.npy` of an array, as numpy writes it, Python objects included."""
    buffer = io.BytesIO()
    np.lib.format.write_array(buffer, array, version=version, allow_pickle=True)
    return buffer.getvalue()


def _npy_with_header(header: str, data: int, version: tuple[int, int] = (1, 0)) -> bytes:
    """The bytes of a `.npy` whose header is this text, whatever it is, followed by `data` bytes of zeros."""
    text = (header + "\n").encode("latin1")
    width = 2 if version == (1, 0) else 4
    return b"\x93NUMPY" + bytes(version) + len(text).to_bytes(width, "little") + text + bytes(data)


@pytest.mark.parametrize("byteorder", BYTE_ORDERS)
@pytest.mark.parametrize("dtype", PIXEL_TYPES)
class TestEveryType:
    def test_npy(self, tmp_path: Path, dtype: str, byteorder: str):
        pixels = pixels_of(dtype)
        path = save_npy(tmp_path / "a.npy", pixels, byteorder)

        for source in _sources(path):
            header = read_header(source)
            assert (header.format, header.width, header.height, header.channels) == ("NPY", 7, 5, 1)
            assert header.dtype == np.dtype(dtype) and header.is_value_image()
            decoded = decode(source)
            assert decoded.dtype == np.dtype(dtype) and decoded.dtype.isnative
            np.testing.assert_array_equal(decoded, pixels)

    @pytest.mark.parametrize(
        "layout",
        [{}, {"rows_per_strip": 2}, {"tile": (16, 16)}, {"bigtiff": True}, {"bigtiff": True, "tile": (16, 16)}],
        ids=["one-strip", "strips", "tiles", "bigtiff", "bigtiff-tiles"],
    )
    def test_tiff(self, tmp_path: Path, dtype: str, byteorder: str, layout: dict):
        """Type and size come from the tags; the pixels from the strips or the tiles, in either byte order."""
        pixels = pixels_of(dtype)
        path = write_tiff(tmp_path / "a.tif", pixels, byteorder, **layout)

        for source in _sources(path):
            header = read_header(source)
            assert (header.format, header.width, header.height, header.channels) == ("TIFF", 7, 5, 1)
            assert header.dtype == np.dtype(dtype)
            decoded = decode(source)
            assert decoded.dtype == np.dtype(dtype) and decoded.dtype.isnative
            np.testing.assert_array_equal(decoded, pixels)


class TestNpy:
    @pytest.mark.parametrize(
        ("shape", "height", "width"),
        [
            ((5, 7), 5, 7),
            ((5, 7, 1), 5, 7),
            ((1, 5, 7), 5, 7),
            ((1, 1, 5, 7), 5, 7),
            ((1, 7), 1, 7),
            ((5, 1), 5, 1),
            ((5, 1, 1), 5, 1),
            ((1, 1), 1, 1),
        ],
    )
    def test_axes_of_length_1_do_not_count(self, tmp_path: Path, shape: tuple, height: int, width: int):
        pixels = np.arange(np.prod(shape), dtype=np.float32).reshape(shape)
        path = save_npy(tmp_path / "a.npy", pixels)

        header = read_header(path)
        assert (header.height, header.width) == (height, width)
        np.testing.assert_array_equal(decode(path), pixels.reshape(height, width))

    @pytest.mark.parametrize("shape", [(5,), (5, 7, 3), (2, 5, 7), (), (0, 5)])
    def test_an_array_of_another_shape_is_refused(self, tmp_path: Path, shape: tuple):
        path = save_npy(tmp_path / "features.npy", np.zeros(shape, dtype=np.float32))
        with pytest.raises(ImageFileError, match=r"'features\.npy' holds an array of shape"):
            read_header(path)

    @pytest.mark.parametrize(
        "array",
        [
            np.zeros((5, 7), dtype=bool),
            np.zeros((5, 7), dtype=np.complex64),
            np.zeros((5, 7), dtype="<U3"),
            np.zeros((5, 7), dtype=[("x", "<f4"), ("y", "<f4")]),
            np.zeros((5, 7), dtype="datetime64[s]"),
        ],
        ids=["bool", "complex", "text", "record", "datetime"],
    )
    def test_numbers_that_are_not_real_numbers_are_refused(self, tmp_path: Path, array: np.ndarray):
        path = save_npy(tmp_path / "a.npy", array)
        with pytest.raises(ImageFileError, match=r"'a\.npy' holds values of type .*one real number per pixel"):
            read_header(path)

    def test_python_objects_are_never_loaded(self, tmp_path: Path):
        path = tmp_path / "a.npy"
        np.save(path, np.array([[object(), None]], dtype=object), allow_pickle=True)
        with pytest.raises(ImageFileError, match=r"'a\.npy' holds Python objects, which are never loaded"):
            decode(path)

    def test_a_float_wider_than_64_bits_is_refused(self, tmp_path: Path):
        path = tmp_path / "a.npy"
        header = "{'descr': '<f16', 'fortran_order': False, 'shape': (2, 2), }"
        path.write_bytes(b"\x93NUMPY\x01\x00" + len(header + "\n").to_bytes(2, "little") + (header + "\n").encode())
        with pytest.raises(ImageFileError, match=r"'a\.npy'"):
            read_header(path)

    def test_a_cut_file_is_refused(self, tmp_path: Path):
        """Its header says more numbers than the file holds: refused from the header, never read (IO-142)."""
        path = save_npy(tmp_path / "a.npy", np.zeros((5, 7), dtype=np.uint16))
        path.write_bytes(path.read_bytes()[:-10])
        message = (
            r"'a\.npy' is a \.npy cut short: its shape \(5, 7\) of uint16 numbers takes 70 bytes, and it holds 60"
        )
        for source in _sources(path):
            with pytest.raises(ImageFileError, match=message):
                read_header(source, "a.npy")
            with pytest.raises(ImageFileError, match=message):
                decode(source, "a.npy")

    @pytest.mark.parametrize(
        ("descr", "shape", "data", "message"),
        [
            ("<u2", (600, 800), 10, r"\(600, 800\) of uint16 numbers takes 960000 bytes, and it holds 10"),
            (
                "<f8",
                (2000000, 2000000),
                16,
                r"\(2000000, 2000000\) of float64 numbers takes 32000000000000 bytes, and it holds 16",
            ),
        ],
        ids=["a few bytes", "more than any file"],
    )
    def test_a_shape_that_the_file_does_not_hold_is_refused(
        self, tmp_path: Path, descr: str, shape: tuple, data: int, message: str
    ):
        path = write_npy_header(tmp_path / "a.npy", descr, shape, data)
        with pytest.raises(
            ImageFileError, match=rf"'a\.npy' is a \.npy cut short: its shape {message} after its header"
        ):
            read_header(path)

    def test_a_negative_axis_is_refused(self, tmp_path: Path):
        path = write_npy_header(tmp_path / "a.npy", "<u2", (-6, 8), 96)
        for source in _sources(path):
            with pytest.raises(
                ImageFileError,
                match=r"'a\.npy' cannot be read as an image: its header gives the shape \(-6, 8\), and an axis "
                "has no negative length",
            ):
                read_header(source, "a.npy")

    def test_is_npy(self, tmp_path: Path):
        path = save_npy(tmp_path / "a.npy", np.zeros((2, 2), dtype=np.uint8))
        assert is_npy(path) and is_npy(path.read_bytes())
        assert not is_npy(IMAGE_JPG_ASSET_URL)

    @pytest.mark.parametrize(
        "data",
        [
            _npy_of(np.zeros(512, dtype=np.float32)),
            _npy_of(np.zeros((5, 7, 3), dtype=np.uint8)),
            _npy_of(np.zeros((0, 7), dtype=np.uint16)),
            _npy_of(np.zeros((5, 7), dtype=bool)),
            _npy_of(np.zeros((5, 7), dtype=[("x", "<f4"), ("y", "<f4")])),
            _npy_of(np.array([[object(), None]], dtype=object)),
            _npy_of(np.zeros((5, 7), dtype=[("名", "<f4"), ("y", "<f4")]), version=(3, 0)),
        ],
        ids=["vector", "colors", "empty", "bool", "records", "objects", "records-of-version-3"],
    )
    def test_an_array_that_reads_well_and_is_not_an_image_says_so(self, tmp_path: Path, data: bytes):
        """The discovery leaves out a folder of them in a source of other media (IO-143)."""
        path = tmp_path / "a.npy"
        path.write_bytes(data)
        for source in _sources(path):
            with pytest.raises(NotAnImageError, match=r"^'a\.npy' "):
                read_header(source, "a.npy")

    @pytest.mark.parametrize("byteorder", BYTE_ORDERS)
    @pytest.mark.parametrize("dtype", ["uint8", "int16", "float32", "uint64"])
    def test_a_npy_of_version_3_decodes_as_numpy_reads_it(self, tmp_path: Path, dtype: str, byteorder: str):
        """Version 3.0 is version 2.0 whose header is UTF-8, which numpy writes for the names of fields that Latin-1
        does not hold, and reads whatever the array holds: an array of numbers is a value image (DATA-64)."""
        pixels = pixels_of(dtype).astype(np.dtype(dtype).newbyteorder(byteorder))
        path = tmp_path / "a.npy"
        path.write_bytes(_npy_of(pixels, version=(3, 0)))
        np.testing.assert_array_equal(np.load(path), pixels)  # as numpy reads it

        for source in _sources(path):
            header = read_header(source, "a.npy")
            assert (header.format, header.width, header.height, header.undecodable) == ("NPY", 7, 5, "")
            assert header.dtype == np.dtype(dtype)
            decoded = decode(source, "a.npy")
            assert decoded.dtype == np.dtype(dtype) and decoded.dtype.isnative
            np.testing.assert_array_equal(decoded, pixels)

    def test_a_npy_of_more_pixels_than_a_value_image_holds_is_refused_from_its_header(self, tmp_path: Path):
        """16385 × 16385 numbers of 8 bits, more than 2^28, which the file holds, sparse: its header is read alone,
        and nothing is allocated for them (DATA-64)."""
        path = write_npy_header(tmp_path / "a.npy", "|u1", (16385, 16385), 0)
        with path.open("r+b") as stream:
            stream.truncate(path.stat().st_size + 16385 * 16385)

        assert read_header(path).undecodable == _TOO_MANY_PIXELS

        def refused() -> None:
            with pytest.raises(ImageFileError, match="^" + re.escape(f"'a.npy' {_TOO_MANY_PIXELS}") + "$"):
                decode(path)

        assert peak_allocation(refused) < 1_000_000

    @pytest.mark.parametrize(
        ("data", "why"),
        [
            (_npy_of(np.zeros((5, 7), dtype=np.uint16))[:-2], "is a .npy cut short: "),
            (_npy_of(np.zeros((5, 7), dtype=np.uint16))[:40], "cannot be read as an image: its header is cut short"),
            (_npy_with_header("{'descr': '<u2', 'fortran_order': False, 'shape': (-5, 7), }", 70), _NEGATIVE),
            (_npy_with_header("{'descr': '<u2, 'fortran_order': False, 'shape': (5, 7), }", 70), _UNPARSED),
            (_npy_with_header("{'descr': '<u2', 'fortran_order': False, 'shape': (5, 7), }\x7f", 70), _UNPARSED),
            (_npy_with_header("{'descr': '<u2', 'fortran_order': False,\n 'shape': (5, 7), \n", 70), _UNPARSED),
            (_npy_with_header("if 1:\n    x\n  y\n", 70), _UNPARSED),  # an IndentationError
            (_npy_with_header("-" * 9000 + "1", 70), _UNPARSED),  # too complex for Python's parser
            (
                _npy_with_header("{}", 70, version=(4, 0)),
                "cannot be read as an image: numpy writes no .npy of version 4.0",
            ),
        ],
        ids=[
            "numbers-cut-short",
            "header-cut-short",
            "negative-axis",
            "string-left-open",
            "non-printable-character",
            "multi-line-statement-left-open",
            "wrong-indentation",
            "nested-too-deep",
            "unknown-version",
        ],
    )
    def test_a_broken_npy_is_a_file_that_does_not_read(self, tmp_path: Path, data: bytes, why: str):
        """A plain ImageFileError that names the file, never another error: it says nothing of the files beside
        it (IO-143), and the import refuses it (IO-142)."""
        path = tmp_path / "a.npy"
        path.write_bytes(data)
        for source in _sources(path):
            with pytest.raises(ImageFileError, match=f"^'a\\.npy' {re.escape(why)}") as raised:
                read_header(source, "a.npy")
            assert not isinstance(raised.value, NotAnImageError)

    def test_a_header_longer_than_its_file_is_never_read(self, tmp_path: Path):
        """numpy reads as many bytes as a header says it holds: 200 MB for this one, which holds 60 (IO-142)."""
        header = "{'descr': '<u2', 'fortran_order': False, 'shape': (5, 7), }\n"
        path = tmp_path / "a.npy"
        path.write_bytes(b"\x93NUMPY\x02\x00" + (200_000_000).to_bytes(4, "little") + header.encode())

        def read() -> None:
            with pytest.raises(ImageFileError, match=r"^'a\.npy' cannot be read as an image: "):
                read_header(path)

        assert peak_allocation(read) < 1_000_000
        cut_short = r"^'a\.npy' cannot be read as an image: its header is cut short: save it again$"
        with pytest.raises(ImageFileError, match=cut_short) as raised:
            read_header(path)
        assert not isinstance(raised.value, NotAnImageError)  # a broken file, which says nothing of its folder

    def test_a_header_longer_than_numpy_reads_is_one_of_records(self, tmp_path: Path):
        """np.save writes a header of more than 10000 characters for a record of hundreds of named fields."""
        path = tmp_path / "a.npy"
        np.save(path, np.zeros(3, dtype=[(f"field_{index}", "<f4") for index in range(600)]))

        for source in _sources(path):
            with pytest.raises(
                NotAnImageError,
                match=r"^'a\.npy' has a header of \d+ characters, as numpy writes for records, where an image holds "
                r"one real number per pixel: save it as an array of numbers$",
            ):
                read_header(source, "a.npy")

    def test_a_file_that_does_not_open_is_refused_naming_it(self, tmp_path: Path):
        folder = tmp_path / "a.npy"
        folder.mkdir()
        for source in (folder, tmp_path / "b.npy"):
            with pytest.raises(ImageFileError, match=rf"^'{source.name}' cannot be read as an image: "):
                read_header(source)


class TestPng:
    def _png(self, image: PIL.Image.Image) -> bytes:
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        return buffer.getvalue()

    def test_16_bit_gray_is_a_value_image(self):
        pixels = np.array([[0, 1000], [40000, 65535]], dtype=np.uint16)
        data = self._png(PIL.Image.fromarray(pixels))

        header = read_header(data)
        assert (header.format, header.width, header.height, header.dtype_name) == ("PNG", 2, 2, "uint16")
        assert header.is_value_image()
        np.testing.assert_array_equal(decode(data), pixels)

    def test_8_bit_gray_is_one_in_a_view_that_declares_uint8(self):
        header = read_header(self._png(PIL.Image.new("L", (3, 2))))
        assert header.dtype_name == "uint8"
        assert not header.is_value_image()
        assert not header.is_value_image("uint16")
        assert header.is_value_image("uint8")

    @pytest.mark.parametrize(("mode", "channels"), [("RGB", 3), ("RGBA", 4), ("LA", 2), ("P", 1)])
    def test_a_color_or_a_palette_is_an_ordinary_image(self, mode: str, channels: int):
        header = read_header(self._png(PIL.Image.new(mode, (3, 2))))
        assert (header.format, header.channels) == ("PNG", channels)
        assert not header.is_value_image("uint8")
        with pytest.raises(ImageFileError, match="one number per pixel"):
            decode(self._png(PIL.Image.new(mode, (3, 2))), "photo.png")

    @pytest.mark.parametrize("dtype", ["uint8", "uint16"])
    def test_a_png_whose_header_says_more_rows_than_its_data_holds_is_refused(self, tmp_path: Path, dtype: str):
        """A header of 3 rows of 3 numbers over the data of 2, which ends there: Pillow would give 0 for the numbers
        of the third, where the browser refuses the file (DATA-64)."""
        path = tmp_path / "b.png"
        PIL.Image.fromarray(pixels_of(dtype, 2, 3)).save(path)
        rewrite_png(path, rows=3)

        with pytest.raises(ImageFileError, match=rf"^'b\.png' {re.escape(_cut_short(2, 3))}$"):
            decode(path)

    @pytest.mark.parametrize("ends", [True, False], ids=["ends", "runs-out"])
    @pytest.mark.parametrize("of_the_third", [0, 2], ids=["after-2-rows", "in-the-third-row"])
    @pytest.mark.parametrize("dtype", ["uint8", "uint16"])
    def test_a_png_whose_image_data_stops_before_its_rows_is_refused(
        self, tmp_path: Path, dtype: str, of_the_third: int, ends: bool
    ):
        """The zlib data of a PNG of 3 rows ends, or runs out as a copy cut short leaves it, before the last bytes of
        its third row (DATA-64)."""
        pixels = pixels_of(dtype, 3, 3)
        path = tmp_path / "b.png"
        PIL.Image.fromarray(pixels).save(path)
        first, second, third = png_rows(pixels)
        rewrite_png(path, data=[deflated(first + second + third[:of_the_third], ends=ends)])

        with pytest.raises(ImageFileError, match=rf"^'b\.png' {re.escape(_cut_short(2, 3))}$"):
            decode(path)

    def test_a_png_without_image_data_is_refused(self, tmp_path: Path):
        path = tmp_path / "b.png"
        PIL.Image.fromarray(pixels_of("uint16", 3, 3)).save(path)
        rewrite_png(path, data=[])

        with pytest.raises(ImageFileError, match=rf"^'b\.png' {re.escape(_cut_short(0, 3))}$"):
            decode(path)

    @pytest.mark.parametrize(("left_out", "given"), [(3, 4), (1, 6)], ids=["before-its-last-pass", "in-its-last-pass"])
    @pytest.mark.parametrize("dtype", ["uint8", "uint16"])
    def test_an_interlaced_png_whose_data_stops_before_its_last_pass_is_refused(
        self, tmp_path: Path, dtype: str, left_out: int, given: int
    ):
        """The last pass of Adam7 holds the odd rows, the last 3 rows of the data of a PNG of 7 rows: Pillow would
        give 0 for the numbers of those that the data does not give (DATA-64)."""
        pixels = pixels_of(dtype, 7, 5)
        path = write_interlaced_png(tmp_path / "b.png", pixels)
        rewrite_png(path, data=[deflated(b"".join(png_rows(pixels, interlaced=True)[:-left_out]))])

        with pytest.raises(ImageFileError, match=rf"^'b\.png' {re.escape(_cut_short(given, 7))}$"):
            decode(path)

    @pytest.mark.parametrize("dtype", ["uint8", "uint16"])
    def test_an_interlaced_png_decodes_as_its_file_stores_it(self, tmp_path: Path, dtype: str):
        pixels = pixels_of(dtype, 7, 5)
        np.testing.assert_array_equal(decode(write_interlaced_png(tmp_path / "a.png", pixels)), pixels)

    @pytest.mark.parametrize("after", ["nothing", "rows", "bytes", "a-chunk", "no-adler-32", "chunks-of-a-byte"])
    @pytest.mark.parametrize("dtype", ["uint8", "uint16"])
    def test_a_png_whose_data_gives_its_rows_decodes_whatever_follows_them(
        self, tmp_path: Path, dtype: str, after: str
    ):
        """Pillow and the browser stop once the data gives the bytes of the rows that the header says: more rows,
        bytes after the zlib data or a chunk of them, a zlib data without its Adler-32, or one in chunks of a byte
        change nothing of its numbers (DATA-64)."""
        pixels = pixels_of(dtype, 5 if after == "rows" else 3, 3)
        path = tmp_path / "a.png"
        PIL.Image.fromarray(pixels).save(path)
        data = png_image_data(path)
        if after == "rows":
            rewrite_png(path, rows=3)
        elif after == "bytes":
            rewrite_png(path, data=[data + b"\x01\x02\x03"])
        elif after == "a-chunk":
            rewrite_png(path, data=[data, b"\x01\x02\x03"])
        elif after == "no-adler-32":
            rewrite_png(path, data=[data[:-_ADLER_32_BYTES]])
        elif after == "chunks-of-a-byte":
            rewrite_png(path, data=[bytes([byte]) for byte in data])

        np.testing.assert_array_equal(decode(path), pixels[:3])

    @pytest.mark.parametrize("where", ["at-its-start", "after-2-rows"])
    def test_a_png_whose_image_data_breaks_before_its_rows_is_refused(self, tmp_path: Path, where: str):
        """The data breaks before it gives the rows: the browser refuses it too, and Pillow once it allocates them
        (DATA-64)."""
        pixels = pixels_of("uint16", 3, 3)
        path = tmp_path / "b.png"
        PIL.Image.fromarray(pixels).save(path)
        first, second, _ = png_rows(pixels)
        if where == "at-its-start":
            # A zlib header, then a stored block whose length and the complement of its length differ.
            data, why = b"\x78\x01" + b"\x01" + struct.pack("<HH", 9, 0), "invalid stored block lengths"
        else:
            # After 2 rows, a block of the type 3, which Deflate does not have.
            data, why = deflated(first + second, ends=False) + b"\x06", "invalid block type"
        rewrite_png(path, data=[data])

        why = _breaks(3, f"Error -3 while decompressing data: {why}")
        with pytest.raises(ImageFileError, match=rf"^'b\.png' {re.escape(why)}$"):
            decode(path)

    @pytest.mark.parametrize(
        "zlib_header",
        [b"\x88\x1c", b"\x78\x20", b"\x78\x02", b"\x77\x09"],
        ids=["a-window-of-64-kib", "a-preset-dictionary", "a-check-that-fails", "another-method"],
    )
    def test_a_png_whose_zlib_header_png_does_not_allow_is_refused(self, tmp_path: Path, zlib_header: bytes):
        """PNG allows zlib data of the method Deflate alone, of a window of 32 KiB at most, without a preset
        dictionary, whose header passes its check: Pillow refuses another once it allocates the rows (DATA-64)."""
        path = tmp_path / "b.png"
        PIL.Image.fromarray(pixels_of("uint16", 3, 3)).save(path)
        rewrite_png(path, data=[zlib_header + png_image_data(path)[2:]])

        why = _breaks(3, "its zlib header is not one that PNG allows")
        with pytest.raises(ImageFileError, match=rf"^'b\.png' {re.escape(why)}$"):
            decode(path)

    def test_a_png_cut_short_is_refused_before_its_rows_are_allocated(self, tmp_path: Path):
        """Pillow allocates the rows that the header says: 2001 rows of 1999 uint16 numbers, 8 MB, of which the
        data of this file gives 2 (DATA-64)."""
        path = tmp_path / "b.png"
        PIL.Image.fromarray(pixels_of("uint16", 2, 1999)).save(path)
        rewrite_png(path, rows=2001)

        def read() -> None:
            with pytest.raises(ImageFileError, match=rf"^'b\.png' {re.escape(_cut_short(2, 2001))}$"):
                decode(path)

        assert peak_allocation(read) < 1_000_000

    def test_a_png_whose_data_reaches_past_the_window_of_its_header_decodes(self, tmp_path: Path):
        """zlib, Pillow and the browser keep a window of 32 KiB, whatever smaller one the zlib header gives: data that
        reaches back past it, over IDAT chunks and more than 1 MiB of rows, gives the numbers that it stores
        (DATA-64)."""
        path = tmp_path / "a.png"
        pixels = write_png_reaching_past_its_window(path)

        for source in _sources(path):
            assert with_data_checked(source, read_header(source, "a.png")).undecodable == ""
            np.testing.assert_array_equal(decode(source, "a.png"), pixels)

    @pytest.mark.parametrize(
        "where",
        ["in-its-chunk", "in-a-chunk-of-its-own", "over-two-chunks", "after-an-empty-chunk", "after-the-end-apart"],
    )
    @pytest.mark.parametrize("dtype", ["uint8", "uint16"])
    def test_a_png_whose_adler_32_is_wrong_is_refused_wherever_it_lies(self, tmp_path: Path, dtype: str, where: str):
        """zlib, given the data whole, reads on after the rows to the end of the Deflate data and its Adler-32,
        wherever its 4 bytes lie, and refuses one that is not the checksum of the bytes, as the browser does: Pillow
        reads it only in the read that completes the rows (DATA-64)."""
        pixels = pixels_of(dtype, 3, 3)
        path = tmp_path / "b.png"
        PIL.Image.fromarray(pixels).save(path)
        blocks, end = zlib_with_its_end_apart(b"".join(png_rows(pixels)))
        data = _with_a_wrong_adler_32(blocks + end)
        body, adler_32 = data[:-_ADLER_32_BYTES], data[-_ADLER_32_BYTES:]
        pieces = {
            "in-its-chunk": [_with_a_wrong_adler_32(png_image_data(path))],
            "in-a-chunk-of-its-own": [body, adler_32],
            "over-two-chunks": [data[:-2], data[-2:]],
            "after-an-empty-chunk": [body, b"", adler_32],
            "after-the-end-apart": [blocks, data[len(blocks) :]],  # the last block and the Adler-32, apart
        }[where]
        rewrite_png(path, data=pieces)

        for source in _sources(path):
            assert with_data_checked(source, read_header(source, "b.png")).undecodable == _WRONG_ADLER_32
            with pytest.raises(ImageFileError, match="^" + re.escape(f"'b.png' {_WRONG_ADLER_32}") + "$"):
                decode(source, "b.png")

    @pytest.mark.parametrize("kept", [1, 2, 3])
    @pytest.mark.parametrize("dtype", ["uint8", "uint16"])
    def test_a_png_whose_data_ends_inside_its_adler_32_decodes(self, tmp_path: Path, dtype: str, kept: int):
        """zlib checks the Adler-32 once it holds its 4 bytes: data that ends before them gives its rows, as a copy
        cut short there leaves it, and the browser decodes it (DATA-64)."""
        pixels = pixels_of(dtype, 3, 3)
        path = tmp_path / "a.png"
        PIL.Image.fromarray(pixels).save(path)
        data = _with_a_wrong_adler_32(png_image_data(path))
        rewrite_png(path, data=[data[: len(data) - _ADLER_32_BYTES + kept]])

        for source in _sources(path):
            assert with_data_checked(source, read_header(source, "a.png")).undecodable == ""
            np.testing.assert_array_equal(decode(source, "a.png"), pixels)

    @pytest.mark.parametrize(
        ("given", "message"), [(-1, _breaks), (0, _breaks_at_the_end)], ids=["at-its-last-byte", "after-its-rows"]
    )
    def test_a_png_whose_data_breaks_at_the_end_of_its_rows_is_refused(
        self, tmp_path: Path, given: int, message: Callable[[int, str], str]
    ):
        """After the bytes of its rows, or before the last of them, a block of the type 3, which Deflate does not have:
        zlib, given the data whole, breaks there in the call that gives the rows. The browser refuses the first; it
        takes the second, which its runtime cannot tell from data that stops (DATA-64)."""
        pixels = pixels_of("uint16", 3, 3)
        path = tmp_path / "b.png"
        PIL.Image.fromarray(pixels).save(path)
        rows = b"".join(png_rows(pixels))
        rewrite_png(path, data=[deflated(rows[: len(rows) + given], ends=False) + b"\x06"])

        why = message(3, "Error -3 while decompressing data: invalid block type")
        for source in _sources(path):
            assert with_data_checked(source, read_header(source, "b.png")).undecodable == why
            with pytest.raises(ImageFileError, match="^" + re.escape(f"'b.png' {why}") + "$"):
                decode(source, "b.png")

    @pytest.mark.parametrize("where", ["before", "after"], ids=["before-its-data", "after-its-data"])
    @pytest.mark.parametrize("kind", [b"zTXt", b"iTXt", b"iCCP"], ids=["ztxt", "itxt", "iccp"])
    def test_a_png_whose_text_or_icc_profile_inflates_past_1_mib_decodes(
        self, tmp_path: Path, kind: bytes, where: str
    ):
        """Pillow refuses a text or an ICC profile that inflates past 1 MiB: the numbers are those of the IHDR chunk
        and the image data, whatever the other chunks hold, as the browser reads them (DATA-64)."""
        pixels = pixels_of("uint16", 3, 5)
        path = tmp_path / "a.png"
        PIL.Image.fromarray(pixels).save(path)
        compressed = zlib.compress(bytes(2 << 20))
        # The keyword or the name, then the compression method; an iTXt chunk says before it that it is compressed,
        # and gives a language and a translated keyword after it.
        data = {b"zTXt": b"Comment\0\0", b"iTXt": b"Comment\0\1\0\0\0", b"iCCP": b"ICC\0\0"}[kind] + compressed
        rewrite_png(path, **{where: (png_chunk(kind, data),)})

        for source in _sources(path):
            np.testing.assert_array_equal(decode(source, "a.png"), pixels)

    @pytest.mark.parametrize(
        "chunk",
        [
            png_chunk(b"tEXt", b"Comment\0a text", crc=0),
            png_chunk(b"iCCP", b"ICC\0\1" + zlib.compress(b"a profile")),
            png_chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 2, 16, 0, 0, 0, 0)),
        ],
        ids=["a-text-whose-crc-is-wrong", "an-icc-profile-of-another-method", "a-second-ihdr-chunk"],
    )
    def test_a_png_whose_chunks_before_its_data_pillow_refuses_or_misreads_decodes(self, tmp_path: Path, chunk: bytes):
        """Pillow checks the CRC of each chunk before the image data and the method of an ICC profile, and takes the
        size of a second IHDR chunk: the numbers are those of the first IHDR chunk and the image data, as the browser
        reads them (DATA-64)."""
        pixels = pixels_of("uint16", 3, 5)
        path = tmp_path / "a.png"
        PIL.Image.fromarray(pixels).save(path)
        rewrite_png(path, before=(chunk,))

        for source in _sources(path):
            assert read_header(source, "a.png").undecodable == ""
            np.testing.assert_array_equal(decode(source, "a.png"), pixels)

    def test_a_png_cut_short_in_a_chunk_after_its_data_decodes(self, tmp_path: Path):
        """Pillow reads the chunks after the image data, and refuses one that the file cuts short, which holds none of
        its numbers (DATA-64)."""
        pixels = pixels_of("uint16", 3, 5)
        path = tmp_path / "a.png"
        PIL.Image.fromarray(pixels).save(path)
        rewrite_png(path, after=(png_chunk(b"tEXt", b"Comment\0" + bytes(100)),))
        data = path.read_bytes()
        path.write_bytes(data[: data.rindex(b"tEXt") + 20])

        for source in _sources(path):
            np.testing.assert_array_equal(decode(source, "a.png"), pixels)

    @pytest.mark.parametrize("cut", [4, 6], ids=["in-its-crc", "in-its-adler-32"])
    def test_a_png_whose_last_idat_chunk_runs_past_its_end_decodes_when_its_rows_are_whole(
        self, tmp_path: Path, cut: int
    ):
        """A copy cut short in its last IDAT chunk, which says more bytes than the file holds: those that it holds
        give the rows (DATA-64)."""
        pixels = pixels_of("uint16", 3, 5)
        path = tmp_path / "a.png"
        PIL.Image.fromarray(pixels).save(path)
        data = path.read_bytes()
        path.write_bytes(data[: data.rindex(b"IEND") - _PNG_CHUNK_LENGTH_BYTES - cut])

        for source in _sources(path):
            assert with_data_checked(source, read_header(source, "a.png")).undecodable == ""
            np.testing.assert_array_equal(decode(source, "a.png"), pixels)

    @pytest.mark.parametrize(
        ("field", "value", "why"),
        [
            (_PNG_IHDR_CRC_AT, bytes(4), "its CRC does not match its bytes, so the file is damaged"),
            (_PNG_IHDR_COMPRESSION_AT, b"\x01", "it says the compression method 1, which PNG does not have"),
            (_PNG_IHDR_FILTER_AT, b"\x01", "it says the filter method 1, which PNG does not have"),
            (_PNG_IHDR_INTERLACE_AT, b"\x02", "it says the interlace method 2, which PNG does not have"),
        ],
        ids=["crc", "compression-method", "filter-method", "interlace-method"],
    )
    def test_a_png_whose_ihdr_chunk_libpng_refuses_is_refused_from_its_header(
        self, tmp_path: Path, field: int, value: bytes, why: str
    ):
        """Every reader of value images checks the IHDR chunk as libpng does, before anything else: Pillow, which
        decodes a copy that keeps the chunk, takes the filter method 1, and reads an interlace method of 2 as Adam7
        (DATA-64)."""
        path = tmp_path / "b.png"
        PIL.Image.fromarray(pixels_of("uint16", 3, 5)).save(path)
        data = bytearray(path.read_bytes())
        data[field : field + len(value)] = value
        if field != _PNG_IHDR_CRC_AT:  # the CRC of the chunk as it is now: its field alone is wrong
            crc = zlib.crc32(data[_PNG_IHDR_TYPE_AT:_PNG_IHDR_CRC_AT])
            data[_PNG_IHDR_CRC_AT : _PNG_IHDR_CRC_AT + 4] = struct.pack(">I", crc)
        path.write_bytes(bytes(data))

        message = f"is a PNG whose IHDR chunk cannot be read: {why}: save it again"
        for source in _sources(path):
            header = read_header(source, "b.png")
            assert (header.width, header.height, header.dtype_name, header.undecodable) == (5, 3, "uint16", message)
            assert with_data_checked(source, header).undecodable == message
            with pytest.raises(ImageFileError, match="^" + re.escape(f"'b.png' {message}") + "$"):
                decode(source, "b.png")

    @pytest.mark.parametrize("cut", [False, True], ids=["of-14-bytes", "cut-inside"])
    def test_a_png_whose_ihdr_chunk_does_not_hold_its_13_bytes_is_refused_from_its_header(
        self, tmp_path: Path, cut: bool
    ):
        """libpng refuses an IHDR chunk of another length than 13 bytes, where Pillow reads the first 13 of a longer
        one, and one that the file cuts (DATA-64)."""
        pixels = pixels_of("uint16", 3, 5)
        path = tmp_path / "b.png"
        fields = struct.pack(">IIBBBBB", 5, 3, 16, 0, 0, 0, 0) + (b"" if cut else b"\0")
        chunks = [png_chunk(b"IHDR", fields), png_chunk(b"IDAT", deflated(b"".join(png_rows(pixels))))]
        path.write_bytes(_PNG_SIGNATURE + b"".join(chunks) + png_chunk(b"IEND", b""))
        if cut:
            path.write_bytes(path.read_bytes()[: _PNG_IHDR_CRC_AT + 2])
        else:
            with PIL.Image.open(path) as image:
                np.testing.assert_array_equal(np.asarray(image), pixels)  # Pillow reads it

        why = "the file ends inside it" if cut else "it holds 14 bytes, where it must hold 13"
        message = f"is a PNG whose IHDR chunk cannot be read: {why}: save it again"
        for source in _sources(path):
            assert read_header(source, "b.png").undecodable == message
            with pytest.raises(ImageFileError, match="^" + re.escape(f"'b.png' {message}") + "$"):
                decode(source, "b.png")

    def test_the_ihdr_chunk_of_an_ordinary_png_is_left_to_pillow(self, tmp_path: Path):
        """A PNG of colors is no value image: the import shows it as it is, as before (IO-143)."""
        path = tmp_path / "photo.png"
        PIL.Image.new("RGB", (3, 2)).save(path)
        data = bytearray(path.read_bytes())
        data[_PNG_IHDR_FILTER_AT] = 1
        data[_PNG_IHDR_CRC_AT : _PNG_IHDR_CRC_AT + 4] = struct.pack(
            ">I", zlib.crc32(data[_PNG_IHDR_TYPE_AT:_PNG_IHDR_CRC_AT])
        )
        path.write_bytes(bytes(data))

        header = read_header(path)
        assert (header.format, header.channels, header.undecodable) == ("PNG", 3, "")

    def test_pillow_s_limit_on_the_size_of_an_image_decides_nothing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """Pillow refuses an image of more pixels than a setting of the process, and warns of one of fewer than
        twice as many: the server decodes a value image by its own limit alone, `MAX_VALUE_IMAGE_PIXELS`, and
        never changes the setting, which the requests that it serves at the same time read (DATA-64)."""
        monkeypatch.setattr(PIL.Image, "MAX_IMAGE_PIXELS", 10)
        pixels = pixels_of("uint16", 3, 5)
        path = tmp_path / "a.png"
        PIL.Image.fromarray(pixels).save(path)
        interlaced = write_interlaced_png(tmp_path / "b.png", pixels_of("uint8", 11, 13))

        with warnings.catch_warnings():
            warnings.simplefilter("error")
            for source in _sources(path):
                np.testing.assert_array_equal(decode(source, "a.png"), pixels)
            np.testing.assert_array_equal(decode(interlaced), pixels_of("uint8", 11, 13))
        assert PIL.Image.MAX_IMAGE_PIXELS == 10

    def test_a_png_of_more_pixels_than_a_value_image_holds_is_refused_from_its_header(self, tmp_path: Path):
        """16385 × 16385 pixels, more than 2^28: the file of a few bytes is refused before anything is allocated
        for them, as the browser refuses it; 16384 × 16384 pixels are as many as a value image holds (DATA-64)."""
        path = tmp_path / "a.png"
        for side in (16384, 16385):
            fields = struct.pack(">IIBBBBB", side, side, 16, 0, 0, 0, 0)
            chunks = [png_chunk(b"IHDR", fields), png_chunk(b"IDAT", deflated(bytes(100))), png_chunk(b"IEND", b"")]
            path.write_bytes(_PNG_SIGNATURE + b"".join(chunks))
            assert read_header(path).undecodable == ("" if side == 16384 else _TOO_MANY_PIXELS)

        def refused() -> None:
            with pytest.raises(ImageFileError, match="^" + re.escape(f"'a.png' {_TOO_MANY_PIXELS}") + "$"):
                decode(path)

        assert peak_allocation(refused) < 1_000_000


class TestTiff:
    def test_8_bit_gray_is_one_in_a_view_that_declares_uint8(self, tmp_path: Path):
        header = read_header(write_tiff(tmp_path / "a.tif", pixels_of("uint8")))
        assert not header.is_value_image() and header.is_value_image("uint8")

    def test_a_tiff_of_several_channels_is_an_ordinary_image(self, tmp_path: Path):
        header = read_header(write_tiff(tmp_path / "a.tif", np.zeros((5, 7, 3), dtype=np.uint16)))
        assert (header.channels, header.dtype_name) == (3, "uint16")
        assert not header.is_value_image("uint16")

    def test_a_tiff_that_pillow_compresses_is_decoded(self, tmp_path: Path):
        pixels = pixels_of("uint16")
        path = tmp_path / "a.tif"
        PIL.Image.fromarray(pixels).save(path, compression="tiff_lzw")

        header = read_header(path)
        assert (header.width, header.height, header.dtype_name) == (7, 5, "uint16")
        np.testing.assert_array_equal(decode(path), pixels)

    @pytest.mark.parametrize(("compression", "encode"), list(_ENCODERS.items()), ids=list(_CODECS))
    @pytest.mark.parametrize("dtype", PIXEL_TYPES)
    def test_a_compressed_tiff_of_any_type_decodes_to_the_numbers_that_it_stores(
        self, tmp_path: Path, dtype: str, compression: int, encode: Callable[[bytes], bytes]
    ):
        """libtiff decompresses a copy of its strips or its tiles as numbers of 8 bits, and the server undoes the
        predictor and reads the byte order, as the browser does: no mode of Pillow, nor OpenCV, decides the type.
        Every type of DATA-62, in strips and in tiles, in either byte order, classic or BigTIFF, of either fill
        order, with each predictor that libtiff undoes after the compression (DATA-64)."""
        pixels = pixels_of(dtype, 17, 19)
        predictors = [1] if compression == 32773 else [1, 2, 3] if np.dtype(dtype).kind == "f" else [1, 2]
        layouts = [{"rows_per_strip": 5}, {"tile": (16, 16)}]
        for predictor, layout, byteorder, bigtiff, fill_order in itertools.product(
            predictors, layouts, BYTE_ORDERS, [False, True], [1, 2]
        ):
            stored = (predictor, layout, byteorder, bigtiff, fill_order)
            path = write_tiff(
                tmp_path / "a.tif",
                pixels,
                byteorder,
                compression=compression,
                encode=encode,
                predictor=predictor,
                bigtiff=bigtiff,
                fill_order=fill_order,
                **layout,
            )
            for source in _sources(path):
                header = read_header(source, "a.tif")
                assert (header.width, header.height, header.dtype_name, header.undecodable) == (19, 17, dtype, "")
                decoded = decode(source, "a.tif")
                assert decoded.dtype == np.dtype(dtype) and decoded.dtype.isnative, stored
                np.testing.assert_array_equal(decoded, pixels, err_msg=str(stored))

    @pytest.mark.parametrize(("compression", "encode"), list(_ENCODERS.items()), ids=list(_CODECS))
    @pytest.mark.parametrize("layout", [{"rows_per_strip": 5}, {"tile": (16, 16)}], ids=["strips", "tiles"])
    @pytest.mark.parametrize("dtype", ["uint16", "float32"])
    def test_a_tiff_decoded_a_band_of_strips_or_tiles_at_a_time_gives_the_numbers_that_it_stores(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        dtype: str,
        compression: int,
        encode: Callable[[bytes], bytes],
        layout: dict,
    ):
        """libtiff decodes the strips or the tiles of a large image a band at a time, and the predictor is undone where
        they lie: here bands of one strip or tile, of a few, and of all, which start and end inside a row of 4 tiles,
        whose last one crosses the right edge (DATA-64)."""
        pixels = pixels_of(dtype, 37, 53)
        predictors = [1] if compression == 32773 else [1, 2, 3] if np.dtype(dtype).kind == "f" else [1, 2]
        for band_bytes, predictor, byteorder in itertools.product(
            [1, 3 * 16 * 16 * 4, 1 << 24], predictors, BYTE_ORDERS
        ):
            monkeypatch.setattr(value_images, "_LIBTIFF_BAND_BYTES", band_bytes)
            path = write_tiff(
                tmp_path / "a.tif",
                pixels,
                byteorder,
                compression=compression,
                encode=encode,
                predictor=predictor,
                **layout,
            )
            for source in _sources(path):
                np.testing.assert_array_equal(
                    decode(source, "a.tif"), pixels, err_msg=str((band_bytes, predictor, byteorder))
                )

    @pytest.mark.parametrize(("compression", "encode"), list(_ENCODERS.items()), ids=list(_CODECS))
    @pytest.mark.parametrize("layout", [{"rows_per_strip": 3}, {"tile": (16, 16)}], ids=["strips", "tiles"])
    def test_strips_or_tiles_whose_byte_counts_reach_into_the_next_decode_from_their_own_data(
        self, tmp_path: Path, compression: int, encode: Callable[[bytes], bytes], layout: dict
    ):
        """Each strip or tile holds the bytes that its byte count gives, here the first bytes of the next one too,
        and of the last one more bytes than the file holds: each is read apart from the others, and its data gives
        its rows before those bytes, which no reader reads (DATA-64)."""
        pixels = pixels_of("float32", 23, 37)
        predictors = [1] if compression == 32773 else [1, 2, 3]
        for predictor, byteorder in itertools.product(predictors, BYTE_ORDERS):
            path = write_tiff(
                tmp_path / "a.tif",
                pixels,
                byteorder,
                compression=compression,
                encode=encode,
                predictor=predictor,
                byte_counts=lambda counts: [count + 5 for count in counts],
                **layout,
            )
            np.testing.assert_array_equal(decode(path), pixels, err_msg=str((predictor, byteorder)))

    @pytest.mark.parametrize(
        ("dtype", "compression"),
        [("uint32", 1), ("float16", 1), ("uint64", 1), ("float32", 5), ("uint16", 8), ("int64", 32773)],
    )
    def test_the_header_says_nothing_of_a_tiff_that_is_decoded(self, tmp_path: Path, dtype: str, compression: int):
        """Stored as they are or compressed, the numbers of every type are read from the strips."""
        path = write_tiff(
            tmp_path / "a.tif", pixels_of(dtype), compression=compression, encode=_ENCODERS.get(compression)
        )
        assert read_header(path).undecodable == ""

    @pytest.mark.parametrize("predictor", [2, 3], ids=["horizontal", "floating-point"])
    @pytest.mark.parametrize("layout", [{"rows_per_strip": 3}, {"tile": (16, 16)}], ids=["strips", "tiles"])
    @pytest.mark.parametrize("dtype", ["uint8", "int8", "uint16", "float32", "uint32", "float16"])
    def test_an_uncompressed_tiff_is_read_from_its_strips_or_its_tiles_whatever_its_predictor(
        self, tmp_path: Path, dtype: str, layout: dict, predictor: int
    ):
        """libtiff undoes a predictor only after a compression, and reads past the tag of a TIFF stored without, as
        the browser does: its numbers are the ones that it stores (DATA-64)."""
        pixels = pixels_of(dtype, 17, 19)
        path = write_tiff(tmp_path / "a.tif", pixels, extra_tags={317: (3, [predictor])}, **layout)

        for source in _sources(path):
            header = read_header(source, "a.tif")
            assert (header.width, header.height, header.dtype_name, header.undecodable) == (19, 17, dtype, "")
            decoded = decode(source, "a.tif")
            assert decoded.dtype == np.dtype(dtype) and decoded.dtype.isnative
            np.testing.assert_array_equal(decoded, pixels)

    @pytest.mark.parametrize("predictor", [2, 3, 4], ids=["horizontal", "floating-point", "unknown"])
    @pytest.mark.parametrize("dtype", ["uint8", "uint16", "float32"])
    def test_a_packbits_tiff_keeps_its_numbers_whatever_its_predictor(
        self, tmp_path: Path, dtype: str, predictor: int
    ):
        """libtiff undoes no predictor after PackBits, and reads past the tag, as the browser does (DATA-64)."""
        pixels = pixels_of(dtype, 17, 19)
        path = write_tiff(
            tmp_path / "a.tif",
            pixels,
            rows_per_strip=5,
            compression=32773,
            encode=packed_bits,
            extra_tags={317: (3, [predictor])},
        )

        for source in _sources(path):
            assert read_header(source, "a.tif").undecodable == ""
            np.testing.assert_array_equal(decode(source, "a.tif"), pixels)

    @pytest.mark.parametrize("name", _WHITE_8_BIT + _WHITE_OF_MORE_BITS)
    def test_a_compressed_tiff_where_0_is_white_decodes_as_its_uncompressed_copy(self, tmp_path: Path, name: str):
        """OpenCV gives 255 - v for the number v of such a TIFF of 8 bits, and -1 - v for a signed one, and Pillow
        255 - v: the copy that libtiff decompresses says that 0 is black, and every type decodes to the numbers
        that it stores, as libtiff wrote them (DATA-64)."""
        dtype = name.split("_")[1]
        pixels = pixels_of(dtype, 17, 19)
        copy = decode(write_tiff(tmp_path / "copy.tif", pixels, extra_tags={262: (3, [0])}))
        np.testing.assert_array_equal(copy, pixels)  # read from its strips, as the browser reads it
        if np.dtype(dtype).itemsize == 1:
            assert np.unique(pixels).size == 256  # each number of its type: the inverse of any of them shows

        for source in _sources(_WHITE_TIFFS / name):
            header = read_header(source, name)
            assert (header.width, header.height, header.dtype_name, header.undecodable) == (19, 17, dtype, "")
            decoded = decode(source, name)
            assert decoded.dtype == np.dtype(dtype) and decoded.dtype.isnative
            np.testing.assert_array_equal(decoded, copy)

    @pytest.mark.parametrize(
        ("name", "order"), [("white_uint8_lzw_strips.tif", "<"), ("white_int8_packbits_tiles.tif", ">")]
    )
    def test_a_compressed_tiff_that_names_its_photometric_twice_decodes_by_its_first_entry(
        self, tmp_path: Path, name: str, order: str
    ):
        """0 is white in its first entry, which libtiff reads, and black in the second, which it ignores: neither
        changes the numbers, which the file stores (DATA-64)."""
        dtype = name.split("_")[1]
        path = tmp_path / name
        shutil.copy(_WHITE_TIFFS / name, path)
        write_entries(path, 262, _short(0, order), _short(1, order))

        for source in _sources(path):
            assert read_header(source, name).undecodable == ""
            np.testing.assert_array_equal(decode(source, name), pixels_of(dtype, 17, 19))

    @pytest.mark.parametrize("compression", [5, 8, 32773], ids=["lzw", "deflate", "packbits"])
    def test_a_compressed_tiff_that_says_no_photometric_decodes(self, tmp_path: Path, compression: int):
        """The PhotometricInterpretation changes neither the numbers nor their order: a TIFF of one channel that
        does not say it holds a value image all the same, as the browser reads it (DATA-64)."""
        pixels = pixels_of("uint16", 17, 19)
        path = write_tiff(
            tmp_path / "a.tif", pixels, rows_per_strip=5, compression=compression, encode=_ENCODERS[compression]
        )
        write_entries(path, 262)

        for source in _sources(path):
            header = read_header(source, "a.tif")
            assert (header.channels, header.dtype_name, header.undecodable) == (1, "uint16", "")
            np.testing.assert_array_equal(decode(source, "a.tif"), pixels)

    @pytest.mark.parametrize("orientation", range(1, 9))
    @pytest.mark.parametrize(
        ("dtype", "compression"),
        [("uint16", "tiff_lzw"), ("uint8", "packbits"), ("float32", "tiff_adobe_deflate")],
        ids=["uint16-lzw", "uint8-packbits", "float32-deflate"],
    )
    def test_a_compressed_tiff_keeps_the_order_of_its_numbers_whatever_its_orientation(
        self, tmp_path: Path, dtype: str, compression: str, orientation: int
    ):
        """The Orientation tag says how to show the image, and changes neither its numbers nor their order: of 5 to
        8, its rows stay its rows, where OpenCV would swap them with its columns (DATA-64)."""
        pixels = pixels_of(dtype)
        path = write_turned_tiff(tmp_path / "a.tif", pixels, orientation, compression)

        for source in _sources(path):
            header = read_header(source, "a.tif")
            assert (header.width, header.height, header.dtype_name, header.undecodable) == (7, 5, dtype, "")
            np.testing.assert_array_equal(decode(source, "a.tif"), pixels)

    @pytest.mark.parametrize(
        "entries",
        [
            [_short(3), _short(1)],
            [_short(2), _short(1)],
            [_short(1), _short(3)],
            [(3, 0, b""), _short(3)],
            [_short(0), _short(3)],
        ],
        ids=["3-then-1", "2-then-1", "1-then-3", "no-number-then-3", "0-then-3"],
    )
    def test_a_compressed_tiff_that_names_its_orientation_twice_keeps_the_order_of_its_numbers(
        self, tmp_path: Path, entries: list
    ):
        """libtiff reads the first entry, and OpenCV turns or flips the numbers as it says: no reader of value
        images does (DATA-64)."""
        pixels = pixels_of("uint16")
        path = write_entries(write_turned_tiff(tmp_path / "a.tif", pixels, 1), 274, *entries)

        for source in _sources(path):
            assert read_header(source, "a.tif").undecodable == ""
            np.testing.assert_array_equal(decode(source, "a.tif"), pixels)

    @pytest.mark.parametrize("predictor", [{}, {317: (3, [2])}], ids=["no-predictor", "predictor"])
    @pytest.mark.parametrize("orientation", range(1, 9))
    @pytest.mark.parametrize("layout", [{"rows_per_strip": 2}, {"tile": (16, 16)}], ids=["strips", "tiles"])
    def test_an_uncompressed_tiff_keeps_the_order_of_its_numbers_whatever_its_orientation(
        self, tmp_path: Path, layout: dict, orientation: int, predictor: dict
    ):
        """Its strips and its tiles are read as the file stores them, as the browser reads them, whatever its predictor
        too, which libtiff undoes only after a compression (DATA-64)."""
        pixels = pixels_of("uint16")
        path = write_tiff(tmp_path / "a.tif", pixels, extra_tags={274: (3, [orientation])} | predictor, **layout)

        assert read_header(path).undecodable == ""
        np.testing.assert_array_equal(decode(path), pixels)

    @pytest.mark.parametrize("entry", list(_ORIENTATIONS.values()), ids=list(_ORIENTATIONS))
    @pytest.mark.parametrize("compressed", [False, True], ids=["uncompressed", "lzw"])
    def test_no_orientation_entry_changes_the_numbers_or_their_order(
        self, tmp_path: Path, compressed: bool, entry: tuple
    ):
        """Whatever it holds, one that libtiff ignores or one that it reads, past the end of the file too: the
        Orientation tag is never read (DATA-64)."""
        pixels = pixels_of("uint16")
        path = tmp_path / "a.tif"
        if compressed:
            write_turned_tiff(path, pixels, 1)
        else:
            write_tiff(path, pixels)
        write_entries(path, 274, entry)

        for source in _sources(path):
            header = read_header(source, "a.tif")
            assert (header.width, header.height, header.dtype_name, header.undecodable) == (7, 5, "uint16", "")
            np.testing.assert_array_equal(decode(source, "a.tif"), pixels)

    def test_a_tag_that_the_image_names_twice_counts_by_its_first_entry(self, tmp_path: Path):
        """As libtiff reads it, and the browser: a BitsPerSample of 16, then of 8, makes numbers of 16 bits."""
        pixels = pixels_of("uint16")
        path = write_entries(write_tiff(tmp_path / "a.tif", pixels), 258, _short(16), _short(8))

        for source in _sources(path):
            assert read_header(source).dtype_name == "uint16"
            np.testing.assert_array_equal(decode(source), pixels)

    @pytest.mark.parametrize(
        ("tag", "entries", "stored"),
        [
            (259, [_short(5), _short(1)], {"compression": 5, "encode": lzw_compressed}),
            (259, [_short(8), _short(32773)], {"compression": 8, "encode": zlib.compress}),
            (317, [_short(2), _short(1)], {"compression": 8, "encode": zlib.compress, "predictor": 2}),
            (266, [_short(2), _short(1)], {"compression": 5, "encode": lzw_compressed, "fill_order": 2}),
        ],
        ids=[
            "compression-lzw-then-none",
            "compression-deflate-then-packbits",
            "predictor-2-then-1",
            "fill-order-2-then-1",
        ],
    )
    def test_a_compressed_tiff_whose_tags_are_named_twice_decodes_by_their_first_entries(
        self, tmp_path: Path, tag: int, entries: list, stored: dict
    ):
        """libtiff, and the browser, read the first entry of each tag (DATA-64)."""
        pixels = pixels_of("uint16", 17, 19)
        path = write_entries(write_tiff(tmp_path / "a.tif", pixels, rows_per_strip=5, **stored), tag, *entries)

        for source in _sources(path):
            assert read_header(source, "a.tif").undecodable == ""
            np.testing.assert_array_equal(decode(source, "a.tif"), pixels)

    @pytest.mark.parametrize(
        ("tag", "stored"),
        [
            (317, {"compression": 8, "encode": zlib.compress, "predictor": 2}),
            (266, {"compression": 5, "encode": lzw_compressed, "fill_order": 2}),
        ],
        ids=["predictor", "fill-order"],
    )
    def test_a_tag_of_one_value_that_holds_two_counts_by_its_first(self, tmp_path: Path, tag: int, stored: dict):
        """A Predictor or a FillOrder of 2, then 1, in one entry: libtiff refuses such an entry, and leaves the
        predictor or the bits as they are, where the browser reads the first value (DATA-64)."""
        pixels = pixels_of("uint16", 17, 19)
        path = write_tiff(tmp_path / "a.tif", pixels, rows_per_strip=5, extra_tags={tag: (3, [2, 1])}, **stored)

        for source in _sources(path):
            assert read_header(source, "a.tif").undecodable == ""
            np.testing.assert_array_equal(decode(source, "a.tif"), pixels)

    def test_a_tag_of_no_value_takes_its_default(self, tmp_path: Path):
        """A SamplesPerPixel of count 0 is one sample per pixel, as Pillow reads it."""
        pixels = pixels_of("uint16")
        path = write_tiff(tmp_path / "a.tif", pixels, extra_tags={277: (3, [])})

        for source in _sources(path):
            header = read_header(source)
            assert (header.width, header.height, header.channels, header.dtype_name) == (7, 5, 1, "uint16")
            np.testing.assert_array_equal(decode(source), pixels)
        with PIL.Image.open(path) as image:
            assert (image.mode, image.size) == ("I;16", (7, 5))

    @pytest.mark.parametrize("tag", [256, 257], ids=["width", "height"])
    def test_a_width_or_a_height_of_no_value_is_refused_naming_the_file(self, tmp_path: Path, tag: int):
        path = write_tiff(tmp_path / "a.tif", pixels_of("uint16"), extra_tags={tag: (4, [])})
        for source in _sources(path):
            with pytest.raises(
                ImageFileError, match=r"^'a\.tif' is a TIFF without its width or its height: save it again$"
            ):
                read_header(source, "a.tif")

    def test_a_first_image_past_what_a_file_addresses_is_refused_naming_the_file(self, tmp_path: Path):
        """A BigTIFF whose first image lies at 2^64 - 1: no seek reaches it, from a file or from bytes."""
        path = tmp_path / "a.tif"
        path.write_bytes(b"II+\x00" + struct.pack("<HHQ", 8, 0, 2**64 - 1))
        for source in _sources(path):
            with pytest.raises(ImageFileError, match=r"^'a\.tif' cannot be read as an image: .*: save it again$"):
                read_header(source, "a.tif")

    def test_a_cut_tiff_is_refused(self, tmp_path: Path):
        path = write_tiff(tmp_path / "a.tif", pixels_of("float32"))
        path.write_bytes(path.read_bytes()[:-8])
        with pytest.raises(ImageFileError, match=r"'a\.tif'"):
            decode(path)

    @pytest.mark.parametrize("rows_per_strip", [17, 2**24 + 1, 2**31 - 1, 2**32 - 1])
    @pytest.mark.parametrize("compression", [1, *_ENCODERS], ids=["uncompressed", *_CODECS])
    def test_a_tiff_of_one_strip_of_more_rows_than_its_image_decodes(
        self, tmp_path: Path, compression: int, rows_per_strip: int
    ):
        """A RowsPerStrip past the rows of the image, such as 2^32 - 1, which TIFF 6.0 gives for one strip, makes
        one strip of all its rows, as the browser reads it (DATA-64)."""
        pixels = pixels_of("float32", 17, 19)
        path = write_tiff(
            tmp_path / "a.tif",
            pixels,
            compression=compression,
            encode=_ENCODERS.get(compression),
            extra_tags={278: (4, [rows_per_strip])},
        )

        for source in _sources(path):
            assert read_header(source, "a.tif").undecodable == ""
            np.testing.assert_array_equal(decode(source, "a.tif"), pixels)

    @pytest.mark.parametrize("layout", [{"rows_per_strip": 4}, {"tile": (16, 16)}], ids=["strips", "tiles"])
    @pytest.mark.parametrize(
        ("compression", "cut"),
        [(1, 0), (5, 0), (8, 2), (8, _ADLER_32_BYTES), (32773, 0)],
        ids=["uncompressed", "lzw", "deflate-in-its-adler-32", "deflate-before-its-adler-32", "packbits"],
    )
    def test_a_strip_or_a_tile_that_runs_past_the_end_of_the_file_decodes_when_its_bytes_give_its_rows(
        self, tmp_path: Path, compression: int, cut: int, layout: dict
    ):
        """Its byte count says more bytes than the file holds from its offset: those that it holds count, and give
        its rows, as every reader of value images reads them; zlib data may end inside its Adler-32, or before it
        (DATA-64)."""
        pixels = pixels_of("uint16", 17, 19)
        path = write_tiff(
            tmp_path / "a.tif",
            pixels,
            compression=compression,
            encode=_ENCODERS.get(compression),
            byte_counts=lambda counts: [*counts[:-1], counts[-1] + 100],
            **layout,
        )
        if cut:
            path.write_bytes(path.read_bytes()[:-cut])

        for source in _sources(path):
            assert read_header(source, "a.tif").undecodable == ""
            np.testing.assert_array_equal(decode(source, "a.tif"), pixels)

    @pytest.mark.parametrize("layout", [{"rows_per_strip": 4}, {"tile": (16, 16)}], ids=["strips", "tiles"])
    def test_an_uncompressed_tiff_cut_in_its_last_strip_or_tile_is_refused_from_its_header(
        self, tmp_path: Path, layout: dict
    ):
        """The bytes that the file holds of it do not give its rows: a tile, those of the whole tile (DATA-64). The
        file ends inside it, and the refusal says it in the browser's words."""
        path = write_tiff(tmp_path / "a.tif", pixels_of("uint16", 17, 19), **layout)
        offset, count = _parts_of(path)[-1], _byte_counts_of(path)[-1]
        path.write_bytes(path.read_bytes()[:-3])

        why = f"is a TIFF cut short: {count} bytes at {offset}, and it holds {count - 3}: save it again"
        for source in _sources(path):
            assert read_header(source, "a.tif").undecodable == why
            with pytest.raises(ImageFileError, match="^" + re.escape(f"'a.tif' {why}") + "$"):
                decode(source, "a.tif")

    @pytest.mark.parametrize(("compression", "codec"), [(8, "Deflate"), (5, "LZW"), (32773, "PackBits")])
    def test_a_compressed_tiff_cut_before_the_data_of_its_rows_is_refused(
        self, tmp_path: Path, compression: int, codec: str
    ):
        """Its last strip holds half its data, which gives fewer bytes than its rows need: refused as the browser
        refuses it, whatever the byte count says (DATA-64)."""
        noise = np.random.default_rng(215).integers(0, 256, size=(16, 11), dtype=np.uint8)  # it compresses badly
        path = write_tiff(
            tmp_path / "a.tif", noise, rows_per_strip=4, compression=compression, encode=_ENCODERS[compression]
        )
        offset, count = _parts_of(path)[-1], _byte_counts_of(path)[-1]
        path.write_bytes(path.read_bytes()[: -(count - count // 2)])

        why = (
            f"is a TIFF cut short: its {codec} strip at byte {offset} holds {count // 2} of its {count} bytes, which "
            "do not give the bytes that its rows need: save it again"
        )
        for source in _sources(path):
            assert read_header(source, "a.tif").undecodable == ""
            with pytest.raises(ImageFileError, match="^" + re.escape(f"'a.tif' {why}") + "$"):
                decode(source, "a.tif")

    def test_an_uncompressed_strip_that_holds_more_than_its_rows_gives_its_first_rows(self, tmp_path: Path):
        """Each strip holds the bytes that its byte count gives, and its numbers are its first: the bytes after them
        are not those of the next strip (DATA-64)."""
        pixels = pixels_of("int16", 17, 19)
        path = write_tiff(tmp_path / "a.tif", pixels, rows_per_strip=4, encode=lambda numbers: numbers + b"\xab" * 13)

        for source in _sources(path):
            assert read_header(source, "a.tif").undecodable == ""
            np.testing.assert_array_equal(decode(source, "a.tif"), pixels)

    @pytest.mark.parametrize("layout", [{"rows_per_strip": 4}, {"tile": (16, 16)}], ids=["strips", "tiles"])
    def test_an_uncompressed_strip_or_tile_whose_byte_count_is_short_of_its_rows_is_refused(
        self, tmp_path: Path, layout: dict
    ):
        """Its byte count says a byte less than its rows need, a tile's those of the whole tile, though the file
        holds them: strips and tiles alike (DATA-64). The file does not end inside it, and the refusal does not say
        that it is cut short, in the browser's words."""
        path = write_tiff(
            tmp_path / "a.tif",
            pixels_of("uint16", 17, 19),
            byte_counts=lambda counts: [counts[0] - 1, *counts[1:]],
            **layout,
        )
        offset, count = _parts_of(path)[0], _byte_counts_of(path)[0]

        kind = "tile" if "tile" in layout else "strip"
        why = f"is a TIFF whose {kind} at byte {offset} holds {count} bytes, where it needs {count + 1}: save it again"
        for source in _sources(path):
            assert read_header(source, "a.tif").undecodable == why
            with pytest.raises(ImageFileError, match="^" + re.escape(f"'a.tif' {why}") + "$"):
                decode(source, "a.tif")

    @pytest.mark.parametrize("layout", [{"rows_per_strip": 3}, {"tile": (16, 16)}], ids=["strips", "tiles"])
    @pytest.mark.parametrize("predictor", [1, 2], ids=["no-predictor", "predictor"])
    @pytest.mark.parametrize(
        ("dtype", "stored"),
        [
            ("uint8", {}),
            ("int8", {"byteorder": ">", "bigtiff": True, "extra_tags": {262: (3, [0])}}),
            ("float64", {"byteorder": ">"}),
        ],
        ids=["uint8", "int8-white-big-endian-bigtiff", "float64-big-endian"],
    )
    def test_a_compressed_tiff_whose_adler_32_is_wrong_is_refused(
        self, tmp_path: Path, dtype: str, stored: dict, predictor: int, layout: dict
    ):
        """libtiff refuses it, as zlib finds that its Adler-32 is not that of the bytes that it gives, and so does
        the browser (DATA-64)."""
        pixels = pixels_of(dtype, 17, 19)
        encode = lambda numbers: _with_a_wrong_adler_32(zlib.compress(numbers))  # noqa: E731
        path = write_tiff(
            tmp_path / "b.tif", pixels, compression=8, encode=encode, predictor=predictor, **layout, **stored
        )

        for source in _sources(path):
            assert read_header(source, "b.tif").undecodable == ""
            with pytest.raises(ImageFileError, match="^" + re.escape(f"'b.tif' {_damaged('Deflate')}") + "$"):
                decode(source, "b.tif")

    @pytest.mark.parametrize("layout", [{"rows_per_strip": 3}, {"tile": (16, 16)}], ids=["strips", "tiles"])
    @pytest.mark.parametrize("dtype", ["uint8", "int8", "uint32"])
    def test_a_compressed_tiff_whose_packbits_data_is_cut_short_is_refused(
        self, tmp_path: Path, dtype: str, layout: dict
    ):
        """Each strip or tile says a byte less than its data needs (DATA-64)."""
        encode = lambda numbers: packed_bits(numbers)[:-1]  # noqa: E731
        path = write_tiff(tmp_path / "b.tif", pixels_of(dtype, 17, 19), compression=32773, encode=encode, **layout)

        with pytest.raises(ImageFileError, match="^" + re.escape(f"'b.tif' {_damaged('PackBits')}") + "$"):
            decode(path)

    @pytest.mark.parametrize("name", ["white_uint8_lzw_tiles.tif", "white_uint8_lzw2_strips.tif"])
    def test_a_compressed_tiff_whose_lzw_data_breaks_is_refused(self, tmp_path: Path, name: str):
        """A strip or a tile starts with a code that LZW has not defined yet (DATA-64)."""
        path = tmp_path / name
        shutil.copy(_WHITE_TIFFS / name, path)
        parts = _parts_of(path)
        at = parts[len(parts) // 2]
        data = bytearray(path.read_bytes())
        data[at : at + 2] = b"\xff\xff"
        path.write_bytes(bytes(data))

        with pytest.raises(ImageFileError, match="^" + re.escape(f"'{name}' {_damaged('LZW')}") + "$"):
            decode(path)

    @pytest.mark.parametrize("kept", [0, 1, 2, 3, 4])
    @pytest.mark.parametrize("layout", [{"rows_per_strip": 3}, {"tile": (16, 16)}], ids=["strips", "tiles"])
    @pytest.mark.parametrize(
        ("dtype", "stored"),
        [
            ("uint8", {"byteorder": ">", "bigtiff": True}),
            ("int8", {"extra_tags": {262: (3, [0])}}),
            ("float32", {"byteorder": ">", "predictor": 3}),
        ],
        ids=["uint8-big-endian-bigtiff", "int8-white", "float32-big-endian-floating-point-predictor"],
    )
    def test_a_compressed_tiff_decodes_as_its_file_stores_it(
        self, tmp_path: Path, dtype: str, stored: dict, layout: dict, kept: int
    ):
        """The copy that libtiff decompresses is a little-endian BigTIFF of 8 bits where 0 is black, whatever the
        file. The Deflate data of each strip or tile ends in its Adler-32 or after it, which zlib checks once it
        holds its 4 bytes (DATA-64)."""
        pixels = pixels_of(dtype, 17, 19)
        encode = lambda numbers: zlib.compress(numbers)[: kept - _ADLER_32_BYTES or None]  # noqa: E731
        path = write_tiff(
            tmp_path / "a.tif", pixels, compression=8, encode=encode, **({"predictor": 2} | stored), **layout
        )

        for source in _sources(path):
            decoded = decode(source, "a.tif")
            assert decoded.dtype == np.dtype(dtype) and decoded.dtype.isnative
            np.testing.assert_array_equal(decoded, pixels)

    @pytest.mark.parametrize("layout", [{}, {"tile": (16, 16)}], ids=["strips", "tiles"])
    def test_a_tiff_compressed_with_jpeg_is_refused_from_its_header(self, tmp_path: Path, layout: dict):
        """JPEG loses numbers, and libjpeg makes up those of damaged data: every reader of value images refuses it,
        whatever its type, at the import too (DATA-64)."""
        path = tmp_path / "a.tif"
        if layout:
            write_tiff(path, pixels_of("uint8", 17, 19), compression=7, **layout)
        else:
            PIL.Image.fromarray(pixels_of("uint8", 17, 19)).save(path, compression="jpeg")

        why = _other_compression("JPEG")
        for source in _sources(path):
            header = read_header(source, "a.tif")
            assert (header.dtype_name, header.undecodable) == ("uint8", why)
            assert with_data_checked(source, header).undecodable == why
            with pytest.raises(ImageFileError, match="^" + re.escape(f"'a.tif' {why}") + "$"):
                decode(source, "a.tif")

    @pytest.mark.parametrize(
        ("compression", "named"),
        [
            (6, "old-style JPEG"),
            (34925, "LZMA"),
            (50000, "ZSTD"),
            (50001, "WebP"),
            (2, "the compression 2"),
            (34712, "the compression 34712"),
        ],
        ids=["old-style-jpeg", "lzma", "zstd", "webp", "ccitt", "jpeg-2000"],
    )
    @pytest.mark.parametrize("dtype", ["uint8", "int8", "uint16", "float64"])
    def test_a_tiff_of_another_compression_is_refused_from_its_header(
        self, tmp_path: Path, dtype: str, compression: int, named: str
    ):
        """Every reader of value images decodes LZW, Deflate and PackBits alone, and refuses any other compression
        whatever the type, with the same advice (DATA-64)."""
        path = write_tiff(tmp_path / "a.tif", pixels_of(dtype), compression=compression)

        why = _other_compression(named)
        assert read_header(path).undecodable == why
        with pytest.raises(ImageFileError, match="^" + re.escape(f"'a.tif' {why}") + "$"):
            decode(path)

    @pytest.mark.parametrize("fill_order", [1, 2])
    @pytest.mark.parametrize("dtype", ["uint8", "int8", "uint16"])
    def test_a_tiff_of_the_lzw_of_the_first_tiffs_is_refused_from_its_data(
        self, tmp_path: Path, dtype: str, fill_order: int
    ):
        """libtiff reads the LZW of the TIFFs before TIFF 5.0, whose data starts with 0, then an odd byte, once
        its bits are in order: no reader of value images does, the browser's included (DATA-64)."""
        pixels = pixels_of(dtype)
        path = write_tiff(tmp_path / "a.tif", pixels, compression=5, encode=old_lzw_compressed, fill_order=fill_order)
        offset = path.stat().st_size - len(old_lzw_compressed(pixels.astype(pixels.dtype.newbyteorder("<")).tobytes()))

        why = (
            f"is a TIFF whose LZW strip at byte {offset} cannot be decoded: it holds the LZW codes of the first "
            "TIFFs, which Pixano does not read: save it again with LZW or Deflate"
        )
        for source in _sources(path):
            header = read_header(source, "a.tif")
            assert header.undecodable == ""
            assert with_data_checked(source, header).undecodable == why
            with pytest.raises(ImageFileError, match="^" + re.escape(f"'a.tif' {why}") + "$"):
                decode(source, "a.tif")

    @pytest.mark.parametrize(
        ("dtype", "predictor"), [("uint8", 3), ("uint16", 3), ("int32", 3), ("float32", 4), ("float64", 34892)]
    )
    def test_a_compressed_tiff_of_another_predictor_is_refused_naming_it(
        self, tmp_path: Path, dtype: str, predictor: int
    ):
        """libtiff undoes no floating-point predictor on whole numbers, nor any other than 1, 2 and 3, nor does the
        browser (DATA-64)."""
        path = write_tiff(
            tmp_path / "a.tif",
            pixels_of(dtype),
            compression=8,
            encode=zlib.compress,
            extra_tags={317: (3, [predictor])},
        )

        why = (
            f"is a TIFF of {dtype} numbers stored with the predictor {predictor}, which cannot be decoded: save it "
            "without a predictor"
        )
        assert read_header(path).undecodable == why
        with pytest.raises(ImageFileError, match="^" + re.escape(f"'a.tif' {why}") + "$"):
            decode(path)

    @pytest.mark.parametrize(
        ("dtype", "compression", "encode"),
        [("uint8", 8, zlib.compress), ("int8", 32773, packed_bits), ("uint16", 32773, packed_bits)],
        ids=["uint8-deflate", "int8-packbits", "uint16-packbits"],
    )
    @pytest.mark.parametrize(
        ("how", "why"),
        [
            (
                "no-byte-counts-of-its-tiles",
                "is a compressed TIFF whose tiles do not say their size and what they hold: save it again",
            ),
            ("an-offset-fewer-than-its-strips", "is a TIFF with 4 strips, where it needs 5: save it again"),
        ],
    )
    def test_a_compressed_tiff_that_does_not_say_where_its_numbers_lie_is_refused(
        self, tmp_path: Path, dtype: str, compression: int, encode: Callable[[bytes], bytes], how: str, why: str
    ):
        """The browser refuses it. libtiff makes up what the file does not say: byte counts that run to its end, and
        offsets of 0, from where it reads the header of the file as a strip (DATA-64)."""
        pixels = pixels_of(dtype, 17, 19)
        path = tmp_path / "b.tif"
        layout = {"tile": (16, 16)} if how == "no-byte-counts-of-its-tiles" else {"rows_per_strip": 4}
        write_tiff(path, pixels, compression=compression, encode=encode, **layout)
        if how == "no-byte-counts-of-its-tiles":
            write_entries(path, 325)
        else:
            offsets = _parts_of(path)
            at = path.read_bytes().index(struct.pack(f"<{len(offsets)}I", *offsets))
            write_entries(path, 273, (4, len(offsets) - 1, struct.pack("<I", at)))

        assert read_header(path).undecodable == why
        with pytest.raises(ImageFileError, match="^" + re.escape(f"'b.tif' {why}") + "$"):
            decode(path)

    def test_a_compressed_tiff_whose_strip_lies_on_its_header_is_refused(self, tmp_path: Path):
        """A strip at the offset 0, whose bytes are the header of the file, which are no Deflate data: the copy that
        libtiff decompresses holds them as that strip (DATA-64)."""
        pixels = pixels_of("uint8", 17, 19)
        path = write_tiff(tmp_path / "b.tif", pixels, rows_per_strip=4, compression=8, encode=zlib.compress)
        offsets = _parts_of(path)
        stored = struct.pack(f"<{len(offsets)}I", *offsets)
        path.write_bytes(path.read_bytes().replace(stored, bytes(4) + stored[4:]))

        with pytest.raises(ImageFileError, match="^" + re.escape(f"'b.tif' {_damaged('Deflate')}") + "$"):
            decode(path)

    @pytest.mark.parametrize(
        ("dtype", "compression", "layout"),
        [("uint8", 5, {"rows_per_strip": 5}), ("uint16", 8, {"tile": (16, 16)}), ("float64", 32773, {})],
        ids=["uint8-lzw-strips", "uint16-deflate-tiles", "float64-packbits"],
    )
    def test_pillow_s_limit_on_the_size_of_an_image_decides_nothing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dtype: str, compression: int, layout: dict
    ):
        """Pillow refuses an image of more pixels than a setting of the process, and warns of one of fewer than
        twice as many: the server decodes a value image by its own limit alone, `MAX_VALUE_IMAGE_PIXELS`, and
        never changes the setting, which the requests that it serves at the same time read (DATA-64)."""
        monkeypatch.setattr(PIL.Image, "MAX_IMAGE_PIXELS", 200)
        pixels = pixels_of(dtype, 17, 19)
        path = write_tiff(tmp_path / "a.tif", pixels, compression=compression, encode=_ENCODERS[compression], **layout)

        with warnings.catch_warnings():
            warnings.simplefilter("error")
            for source in _sources(path):
                np.testing.assert_array_equal(decode(source, "a.tif"), pixels)
        assert PIL.Image.MAX_IMAGE_PIXELS == 200

    @pytest.mark.parametrize("compression", [1, 5], ids=["uncompressed", "lzw"])
    def test_a_tiff_of_more_pixels_than_a_value_image_holds_is_refused_from_its_header(
        self, tmp_path: Path, compression: int
    ):
        """16385 × 16385 pixels, more than 2^28: the file of a few bytes is refused before anything is allocated
        for them, as the browser refuses it (DATA-64)."""
        path = write_tiff(
            tmp_path / "a.tif",
            pixels_of("uint16"),
            compression=compression,
            encode=_ENCODERS.get(compression),
            extra_tags={256: (4, [16385]), 257: (4, [16385])},
        )

        for source in _sources(path):
            header = read_header(source, "a.tif")
            assert (header.width, header.height, header.undecodable) == (16385, 16385, _TOO_MANY_PIXELS)

            def refused(source: Path | bytes = source) -> None:
                with pytest.raises(ImageFileError, match="^" + re.escape(f"'a.tif' {_TOO_MANY_PIXELS}") + "$"):
                    decode(source, "a.tif")

            assert peak_allocation(refused) < 1_000_000

    def test_a_compressed_tiff_of_tiles_of_more_pixels_than_an_image_is_refused_from_its_header(self, tmp_path: Path):
        """libtiff decompresses each tile whole, past the edges of the image too: a tile of 16400 × 16400 pixels,
        more than 2^28, would take more memory than any value image (DATA-64)."""
        path = write_tiff(
            tmp_path / "a.tif",
            pixels_of("uint8", 17, 19),
            tile=(16, 16),
            compression=8,
            encode=zlib.compress,
            extra_tags={322: (4, [16400]), 323: (4, [16400])},
        )

        why = (
            "is a TIFF of tiles of 16400 × 16400 pixels, and a tile holds 268435456 pixels at most: save it with "
            "smaller tiles, or in strips"
        )
        assert read_header(path).undecodable == why
        with pytest.raises(ImageFileError, match="^" + re.escape(f"'a.tif' {why}") + "$"):
            decode(path)

    @pytest.mark.parametrize(("compression", "codec"), [(5, "LZW"), (32773, "PackBits")])
    @pytest.mark.parametrize("layout", [{}, {"tile": (16, 16)}], ids=["strips", "tiles"])
    def test_lzw_or_packbits_data_of_more_bytes_than_pillow_decodes_is_refused_from_its_header(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, layout: dict, compression: int, codec: str
    ):
        """Pillow decodes no strip or tile of more than 2^31 - 1 bytes, which a value image of 2^28 numbers of 8
        bytes in one strip gives: here a limit of 100 bytes stands for it (DATA-64)."""
        monkeypatch.setattr(value_images, "_PILLOW_MAX_STRIP_BYTES", 100)
        path = write_tiff(
            tmp_path / "a.tif",
            pixels_of("uint16", 17, 19),
            compression=compression,
            encode=_ENCODERS[compression],
            **layout,
        )

        kind, given = ("tile", 16 * 16 * 2) if layout else ("strip", 17 * 19 * 2)
        why = (
            f"is a TIFF whose {codec} {kind}s give {given} bytes each, and Pixano decodes 100 bytes of a {kind} at "
            "most: save it in more strips, or in smaller tiles, or with Deflate"
        )
        assert read_header(path).undecodable == why
        with pytest.raises(ImageFileError, match="^" + re.escape(f"'a.tif' {why}") + "$"):
            decode(path)

    @pytest.mark.parametrize("layout", [{}, {"tile": (16, 16)}], ids=["strips", "tiles"])
    def test_deflate_data_of_more_bytes_than_pillow_decodes_is_inflated_by_zlib(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, layout: dict
    ):
        """zlib inflates it as libtiff has it do, in one call that asks for the bytes of its rows (DATA-64)."""
        monkeypatch.setattr(value_images, "_PILLOW_MAX_STRIP_BYTES", 100)
        pixels = pixels_of("float32", 17, 19)
        path = write_tiff(tmp_path / "a.tif", pixels, compression=8, encode=zlib.compress, predictor=3, **layout)

        for source in _sources(path):
            np.testing.assert_array_equal(decode(source, "a.tif"), pixels)

    @pytest.mark.parametrize(
        ("compression", "encode"),
        [
            (8, lambda numbers: zlib.compress(numbers) + b"\xab" * _MORE_THAN_LIBTIFF_READS),
            (8, lambda numbers: _deflated_after_empty_blocks(numbers, _MORE_THAN_LIBTIFF_READS)),
            (5, lambda numbers: lzw_compressed(numbers) + b"\xab" * _MORE_THAN_LIBTIFF_READS),
            (5, lambda numbers: lzw_compressed(numbers, leading_clears=_MORE_THAN_LIBTIFF_READS * 8 // 9)),
            (32773, lambda numbers: b"\x80" * _MORE_THAN_LIBTIFF_READS + packed_bits(numbers)),
        ],
        ids=[
            "deflate-and-bytes-after-it",
            "deflate-of-empty-blocks",
            "lzw-and-bytes-after-it",
            "lzw-of-clear-codes",
            "packbits-of-no-operations",
        ],
    )
    def test_a_strip_of_far_more_data_than_its_numbers_decodes_from_all_its_data(
        self, tmp_path: Path, compression: int, encode: Callable[[bytes], bytes]
    ):
        """libtiff reads at most 10 times the bytes of a strip, and 4096 more, of data of more than 1 MiB, where the
        browser reads all of it: such data that gives its numbers past what libtiff reads decodes (DATA-64)."""
        pixels = pixels_of("uint8", 17, 19)
        path = write_tiff(tmp_path / "a.tif", pixels, compression=compression, encode=encode)

        for source in _sources(path):
            np.testing.assert_array_equal(decode(source, "a.tif"), pixels)

    def test_a_strip_whose_wrong_adler_32_lies_past_what_libtiff_reads_is_refused(self, tmp_path: Path):
        """Empty Deflate blocks, which give no byte, lie between its numbers and its Adler-32: zlib reads through
        them to the Adler-32, as it does given all the data, and the browser with it (DATA-64)."""
        encode = lambda numbers: _with_a_wrong_adler_32(  # noqa: E731
            _deflated_after_empty_blocks(numbers, _MORE_THAN_LIBTIFF_READS)
        )
        path = write_tiff(tmp_path / "a.tif", pixels_of("uint8", 17, 19), compression=8, encode=encode)

        why = (
            f"is a TIFF whose Deflate strip at byte {_parts_of(path)[0]} cannot be decoded (Error -3 while "
            "decompressing data: incorrect data check), so the file is damaged: save it again"
        )
        with pytest.raises(ImageFileError, match="^" + re.escape(f"'a.tif' {why}") + "$"):
            decode(path)

    def test_strips_that_share_2_mib_of_lzw_clear_codes_decode_in_under_a_second(self, tmp_path: Path):
        """A uint16 TIFF of 1 × 64 whose 64 strips share one part of 2 MiB of LZW, codes that clear its table before
        its numbers: the part is decoded once, and the codes are skipped at once, where each strip took half a second
        (RC5S-1). Each strip gives the numbers of the part, as the browser reads them (DATA-64)."""
        pixels = (np.arange(64, dtype=np.uint16) * 1000 + 0xABC).reshape(64, 1)
        path = write_tiff(
            tmp_path / "a.tif",
            pixels,
            rows_per_strip=1,
            compression=5,
            encode=lambda numbers: _LZW_CLEARS_OF_2_MIB + lzw_compressed(numbers),
            data_of=[0] * 64,
        )

        for source in _sources(path):
            started = time.perf_counter()
            numbers = decode(source, "a.tif")
            assert time.perf_counter() - started < 1
            np.testing.assert_array_equal(numbers, np.full_like(pixels, 0xABC))

    @pytest.mark.parametrize("copies", ["of-all", "of-one-at-a-time"])
    @_SHARING_BANDS
    @_SHARING_LAYOUTS
    @_SHARING_ENCODERS
    def test_strips_or_tiles_that_share_data_give_its_numbers_whatever_their_rows_need(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        compression: int,
        encode: Callable[[bytes], bytes],
        layout: dict,
        height: int,
        count: int,
        band_bytes: int | None,
        copies: str,
    ):
        """Every other strip or tile holds the data of one of the first three, in its band or in one before it: each
        gives the numbers of that data, the last strip, of fewer rows, its first rows (DATA-64). Strips or tiles of
        later bands take them from copies, of all the data that they share, or of one strip or tile at a time: the
        data of the others is then decoded again by each band that holds it."""
        if band_bytes is not None:
            monkeypatch.setattr(value_images, "_LIBTIFF_BAND_BYTES", band_bytes)
        if copies == "of-one-at-a-time":
            rows, columns = (layout["rows_per_strip"], 40) if "tile" not in layout else layout["tile"][::-1]
            monkeypatch.setattr(value_images, "_SHARED_ROWS_BYTES", rows * columns * 2)
        pixels = pixels_of("uint16", height, 40)
        data_of = _every_other_shares(count)
        path = write_tiff(
            tmp_path / "a.tif", pixels, compression=compression, encode=encode, data_of=data_of, **layout
        )
        assert len(_parts_of(path)) == count > len(set(_parts_of(path))) == len(set(data_of))

        for source in _sources(path):
            np.testing.assert_array_equal(decode(source, "a.tif"), _numbers_of_shared_data(pixels, data_of, layout))

    @_SHARING_BANDS
    @_SHARING_LAYOUTS
    @_SHARING_ENCODERS
    def test_data_that_strips_or_tiles_share_is_decoded_once(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        compression: int,
        encode: Callable[[bytes], bytes],
        layout: dict,
        height: int,
        count: int,
        band_bytes: int | None,
    ):
        """libtiff decodes each data once, whichever bands its strips or tiles lie in, and so do zlib or Pixano's
        decoders where libtiff reads only its first bytes (`_libtiff_band`, `_decoded_whole`): a small file of many
        strips that share megabytes of data costs one decoding of it (RC5S-1)."""
        if band_bytes is not None:
            monkeypatch.setattr(value_images, "_LIBTIFF_BAND_BYTES", band_bytes)
        decoded: list[tuple[str, int]] = []  # the decoder and the offset of each data decoded
        libtiff_band, decoded_whole = value_images._libtiff_band, value_images._decoded_whole

        def through_libtiff(stream: io.BufferedIOBase, layout: object, parts: list, *rest: object) -> object:
            decoded.extend(("libtiff", part.offset) for part in parts)
            return libtiff_band(stream, layout, parts, *rest)

        def whole(stream: io.BufferedIOBase, layout: object, part: object, *rest: object) -> object:
            decoded.append(("whole", part.offset))
            return decoded_whole(stream, layout, part, *rest)

        monkeypatch.setattr(value_images, "_libtiff_band", through_libtiff)
        monkeypatch.setattr(value_images, "_decoded_whole", whole)
        path = write_tiff(
            tmp_path / "a.tif",
            pixels_of("uint16", height, 40),
            compression=compression,
            encode=encode,
            data_of=_every_other_shares(count),
            **layout,
        )

        for source in _sources(path):
            decoded.clear()
            decode(source, "a.tif")
            assert sorted(decoded) == sorted(set(decoded))
            assert {offset for _, offset in decoded} == set(_parts_of(path))

    def test_strips_that_overlap_in_2_mib_of_lzw_clear_codes_decode_in_under_a_second(self, tmp_path: Path):
        """Eight strips lie in one run of 2 MiB of LZW codes that clear its table, each 9 bytes after the one before,
        and hold the rest of it, then the numbers of the first: none shares its data, and the codes are skipped at
        once, where each strip took half a second (RC5S-1). Each gives the numbers of the first, as the browser reads
        them (DATA-64)."""
        pixels = (np.arange(8, dtype=np.uint16) * 1000 + 0xABC).reshape(8, 1)
        path = write_tiff(
            tmp_path / "a.tif",
            pixels,
            rows_per_strip=1,
            compression=5,
            encode=lambda numbers: _LZW_CLEARS_OF_2_MIB + lzw_compressed(numbers),
            data_of=[0] * 8,
            offsets=lambda offsets: [offset + len(_EIGHT_LZW_CLEARS) * index for index, offset in enumerate(offsets)],
            byte_counts=lambda counts: [count - len(_EIGHT_LZW_CLEARS) * index for index, count in enumerate(counts)],
        )
        assert len(set(_parts_of(path))) == 8

        for source in _sources(path):
            started = time.perf_counter()
            numbers = decode(source, "a.tif")
            assert time.perf_counter() - started < 1
            np.testing.assert_array_equal(numbers, np.full_like(pixels, 0xABC))

    def test_strips_that_share_data_cut_short_are_refused_naming_the_first_of_them(self, tmp_path: Path):
        """Three strips share the data of the last one that the file holds, which it cuts: the refusal names the
        first of them, as it names a strip of its own data (DATA-64)."""
        noise = np.random.default_rng(215).integers(0, 256, size=(16, 11), dtype=np.uint8)  # it compresses badly
        path = write_tiff(
            tmp_path / "a.tif", noise, rows_per_strip=4, compression=5, encode=lzw_compressed, data_of=[0, 1, 1, 1]
        )
        offset, count = _parts_of(path)[1], _byte_counts_of(path)[1]
        path.write_bytes(path.read_bytes()[: -(count - count // 2)])

        why = (
            f"is a TIFF cut short: its LZW strip at byte {offset} holds {count // 2} of its {count} bytes, which do "
            "not give the bytes that its rows need: save it again"
        )
        for source in _sources(path):
            with pytest.raises(ImageFileError, match="^" + re.escape(f"'a.tif' {why}") + "$"):
                decode(source, "a.tif")

    @pytest.mark.parametrize("layout", [{"rows_per_strip": 4}, {"tile": (16, 16)}], ids=["strips", "tiles"])
    def test_strips_or_tiles_that_share_data_that_breaks_are_refused(self, tmp_path: Path, layout: dict):
        """Every other one holds the data of the second one, which starts with a code that LZW has not defined yet
        (DATA-64)."""
        data_of = [1 if index % 2 else index for index in range(9)]  # 9 strips of 4 rows, or 9 tiles
        path = write_tiff(
            tmp_path / "a.tif",
            pixels_of("uint16", 33, 40),
            compression=5,
            encode=lzw_compressed,
            data_of=data_of,
            **layout,
        )
        at = _parts_of(path)[1]
        data = bytearray(path.read_bytes())
        data[at : at + 2] = b"\xff\xff"
        path.write_bytes(bytes(data))

        for source in _sources(path):
            with pytest.raises(ImageFileError, match="^" + re.escape(f"'a.tif' {_damaged('LZW')}") + "$"):
                decode(source, "a.tif")


class TestOtherFiles:
    def test_a_jpeg_is_an_ordinary_image(self):
        header = read_header(IMAGE_JPG_ASSET_URL)
        assert (header.format, header.channels, header.dtype) == ("JPEG", 3, None)
        assert not header.is_value_image("uint8")

    def test_a_file_that_is_no_image_is_refused(self, tmp_path: Path):
        path = tmp_path / "notes.png"
        path.write_bytes(b"not an image at all")
        with pytest.raises(ImageFileError, match=r"'notes\.png' is not an image of a format that Pixano reads"):
            read_header(path)
