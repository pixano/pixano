# =================================
# Copyright: CEA-LIST/DIASI/SIALV
# Author : pixano@cea.fr
# License: CECILL-C
# =================================

"""Base64 data-URI recognition for request media, and the reading of ordinary and value images."""

import base64
import math
import sys
import zlib
from io import BytesIO

import numpy as np
import pytest
from PIL import Image

from pixano_inference.schemas import ImageRead
from pixano_inference.utils.media import (
    VideoReader,
    convert_string_to_image,
    convert_string_video_to_bytes_or_path,
    extract_media_from_base64,
    is_base64_image,
    is_base64_video,
    list_frames,
    read_image,
)
from pixano_inference.utils.media_security import MediaPolicy
from pixano_inference.utils.value_images import automatic_range
from tests.value_image_files import (
    DEPTH_IMAGES,
    data_uri,
    jpeg_bytes,
    npy_bytes,
    packbits,
    pillow_tiff_bytes,
    png_bytes,
    tiff_bytes,
)


@pytest.mark.parametrize("subtype", ["mp4", "webm", "quicktime", "x-msvideo", "3gpp2"])
def test_video_data_uri_is_recognised_whatever_its_subtype(subtype):
    assert is_base64_video(f"data:video/{subtype};base64,AAAA")
    assert not is_base64_image(f"data:video/{subtype};base64,AAAA")


@pytest.mark.parametrize("subtype", ["jpeg", "png", "jp2", "svg+xml", "vnd.microsoft.icon"])
def test_image_data_uri_is_recognised_whatever_its_subtype(subtype):
    assert is_base64_image(f"data:image/{subtype};base64,AAAA")
    assert not is_base64_video(f"data:image/{subtype};base64,AAAA")


@pytest.mark.parametrize("string", ["/videos/clip.mp4", "data:video/;base64,AAAA", "video/mp4;base64,AAAA"])
def test_other_strings_are_not_data_uris(string):
    assert not is_base64_video(string)


def test_mp4_data_uri_is_decoded_to_its_bytes():
    payload = b"\x00\x00\x00\x18ftypmp42"
    data_uri = "data:video/mp4;base64," + base64.b64encode(payload).decode()

    assert extract_media_from_base64(data_uri) == base64.b64encode(payload).decode()
    assert convert_string_video_to_bytes_or_path(data_uri) == payload


# --- Images: ordinary ones as 0.7.1 reads them, value images with their numbers -------------------


DEPTH = {"modality": "depth", "dtype": "uint16", "unit": "mm"}


@pytest.fixture
def policy(monkeypatch, tmp_path):
    """The default media policy, with ``tmp_path`` as its media root."""
    policy = MediaPolicy(media_roots=(tmp_path.resolve(),))
    monkeypatch.setattr("pixano_inference.utils.media.get_media_policy", lambda: policy)
    return policy


def _gray(read) -> np.ndarray:
    """The gray levels of a value image read for a model made for photos: an RGB image of equal channels."""
    assert read.image.mode == "RGB"
    pixels = np.asarray(read.image)
    assert (pixels[..., 0] == pixels[..., 1]).all() and (pixels[..., 1] == pixels[..., 2]).all()
    return pixels[..., 0]


def _extremes(dtype) -> np.ndarray:
    """Numbers of a type that a wrong decoder changes: its ends, and both sides of zero."""
    dtype = np.dtype(dtype)
    if dtype.kind in "iu":
        info = np.iinfo(dtype)
        values = [int(info.min), int(info.min) + 1, 0, 1, int(info.max) // 2 + 1, int(info.max)]
    else:
        finfo = np.finfo(dtype)
        values = [-float(finfo.max), -1.5, 0.0, float(finfo.tiny), 2.25, float(finfo.max)]
    return np.array(values, dtype=dtype).reshape(2, 3)


_ORDINARY = {
    "jpeg": jpeg_bytes,
    "8-bit color png": lambda: png_bytes((np.arange(48) * 5).astype(np.uint8).reshape(4, 4, 3)),
    "8-bit gray png": lambda: png_bytes((np.arange(16) * 16).astype(np.uint8).reshape(4, 4)),
    "png with alpha": lambda: png_bytes((np.arange(64) * 4).astype(np.uint8).reshape(4, 4, 4)),
    "8-bit gray tiff": lambda: pillow_tiff_bytes((np.arange(16) * 16).astype(np.uint8).reshape(4, 4)),
}


@pytest.mark.parametrize("kind", sorted(_ORDINARY))
@pytest.mark.parametrize(
    "call", [{}, {"pixel_values": DEPTH, "range": [0, 10]}], ids=["alone", "with pixel values and a range"]
)
def test_an_ordinary_image_is_read_as_0_7_1_reads_it(policy, kind, call):
    payload = _ORDINARY[kind]()
    expected = Image.open(BytesIO(payload)).convert("RGB")  # what 0.7.1 gives a model

    read = read_image(payload, **call)

    assert read.image.mode == "RGB" and read.image.size == expected.size
    assert read.image.tobytes() == expected.tobytes()
    assert read.image.tobytes() == convert_string_to_image(payload).tobytes()
    assert not read.is_value_image and read.numbers is None and read.range is None
    assert read.read == ImageRead()


def test_an_ordinary_image_is_read_from_every_reference(policy, monkeypatch, tmp_path):
    payload = jpeg_bytes()
    (tmp_path / "photo.jpg").write_bytes(payload)
    monkeypatch.setattr("pixano_inference.utils.media.fetch_url_bytes", lambda url, max_bytes, policy: payload)
    expected = Image.open(BytesIO(payload)).convert("RGB").tobytes()

    for reference in [
        payload,
        data_uri(payload, "image/jpeg"),
        str(tmp_path / "photo.jpg"),
        tmp_path / "photo.jpg",
        "https://example.com/photo.jpg",
    ]:
        assert read_image(reference).image.tobytes() == expected


def test_a_16_bit_depth_map_is_read_on_its_automatic_range(policy):
    path = DEPTH_IMAGES / "000067.png"
    numbers = np.asarray(Image.open(path)).astype(np.uint16)

    read = read_image(path.read_bytes(), pixel_values=DEPTH)

    assert read.is_value_image
    assert read.numbers.dtype == np.uint16 and np.array_equal(read.numbers, numbers)
    assert read.range == automatic_range(numbers)
    assert read.read == ImageRead(range=read.range, width=640, height=480)
    gray = _gray(read)
    assert gray.shape == (480, 640)
    assert (gray[numbers <= read.range[0]] == 0).all() and (gray[numbers >= read.range[1]] == 255).all()


def test_a_depth_map_is_painted_from_black_at_its_minimum_to_white_at_its_maximum(policy):
    read = read_image((DEPTH_IMAGES / "000934.png").read_bytes())

    assert read.numbers.tolist() == [[1, 2, 3], [4, 5, 6]]
    assert read.range == (1, 6)
    assert _gray(read).tolist() == [[0, 51, 102], [153, 204, 255]]


def test_the_range_of_the_call_is_the_one_taken(policy):
    numbers = np.array([[1, 2, 3], [4, 5, 6]], dtype=np.uint16)

    read = read_image(npy_bytes(numbers), pixel_values=DEPTH, range=["2", 5])

    assert read.range == (2, 5) and read.read.range == (2, 5)
    assert _gray(read).tolist() == [[0, 0, 85], [170, 255, 255]]


def test_a_model_made_for_numbers_gets_them_as_the_file_holds_them(policy):
    numbers = np.array([[2**64 - 2, 2**64 - 1]], dtype=np.uint64)
    pixel_values = {"modality": "count", "dtype": "uint64", "invalidValues": [str(2**64 - 1)]}

    read = read_image(npy_bytes(numbers), pixel_values=pixel_values, numbers=True)

    assert read.image is None and read.range is None
    assert read.numbers.dtype == np.uint64 and read.numbers.tolist() == [[2**64 - 2, 2**64 - 1]]
    assert read.pixel_values.invalid_values == [2**64 - 1]
    assert read.read == ImageRead(width=2, height=1)


def test_a_pixel_that_holds_no_value_is_black(policy):
    numbers = np.array([[np.nan, 0.5], [1.5, 2.5], [9.0, 2.0]], dtype=np.float32)
    pixel_values = {"modality": "depth", "dtype": "float32", "invalidValues": [9.0]}

    read = read_image(npy_bytes(numbers), pixel_values=pixel_values)

    assert np.array_equal(read.numbers, numbers, equal_nan=True)
    assert read.range == (0.5, 2.5)
    assert _gray(read).tolist() == [[0, 0], [128, 255], [0, 191]]


@pytest.mark.parametrize("shape", [(2, 3), (2, 3, 1), (1, 2, 3)])
def test_a_npy_of_one_number_per_pixel_is_read_by_rows_and_columns(policy, shape):
    numbers = np.arange(6, dtype=np.int16).reshape(shape)

    read = read_image(npy_bytes(numbers), numbers=True)

    assert read.numbers.tolist() == [[0, 1, 2], [3, 4, 5]]
    assert read.read == ImageRead(width=3, height=2)


@pytest.mark.parametrize(
    ("shape", "rows", "columns"),
    [
        ((480, 1, 640), 480, 640),
        ((1, 1, 480, 640), 480, 640),
        ((1, 640, 1), 640, 1),  # a single long axis that is not the last holds the rows
        ((480, 1, 1), 480, 1),
        ((480, 1), 480, 1),
        ((1, 640), 1, 640),  # a single long axis that is the last holds the columns
        ((1, 1, 1), 1, 1),
    ],
)
def test_the_axes_of_length_1_of_a_npy_do_not_count_as_for_an_import(policy, shape, rows, columns):
    """The rule of Pixano's import (IO-142), so that the server reads the size that the dataset records."""
    numbers = np.arange(math.prod(shape), dtype=np.float32).reshape(shape)

    read = read_image(npy_bytes(numbers), numbers=True)

    assert read.numbers.shape == (rows, columns)
    assert np.array_equal(read.numbers, numbers.reshape(rows, columns))
    assert read.read == ImageRead(width=columns, height=rows)


@pytest.mark.parametrize("shape", [(4,), (2, 3, 3), (1, 2, 3, 4)])
def test_a_npy_of_more_than_one_number_per_pixel_or_of_one_axis_is_refused(policy, shape):
    with pytest.raises(ValueError, match="at least two axes, at most two of them longer than 1"):
        read_image(npy_bytes(np.zeros(shape, dtype=np.float32)))


def test_a_fortran_ordered_or_big_endian_npy_keeps_its_numbers(policy):
    numbers = np.asfortranarray(np.arange(6, dtype=">f8").reshape(2, 3))

    read = read_image(npy_bytes(numbers), numbers=True)

    assert read.numbers.dtype == np.dtype("float64") and read.numbers.tolist() == numbers.tolist()


@pytest.mark.parametrize(
    ("array", "message"),
    [
        (np.zeros((2, 3, 3), dtype=np.uint8), "one number per pixel"),
        (np.zeros((4,), dtype=np.float32), "one number per pixel"),
        (np.zeros((0, 3), dtype=np.float32), "no pixel"),
        (np.zeros((2, 2), dtype=np.complex64), "complex64"),
        (np.zeros((2, 2), dtype=bool), "bool"),
    ],
)
def test_a_npy_that_is_not_a_value_image_is_refused(policy, array, message):
    with pytest.raises(ValueError, match=message):
        read_image(npy_bytes(array))


def test_a_npy_of_python_objects_is_refused_unread(policy):
    buffer = BytesIO()
    np.save(buffer, np.array([[{"a": 1}]], dtype=object), allow_pickle=True)

    with pytest.raises(ValueError, match="Python objects"):
        read_image(buffer.getvalue())


def test_a_truncated_npy_is_refused(policy):
    payload = npy_bytes(np.arange(100, dtype=np.float64).reshape(10, 10))

    with pytest.raises(ValueError, match="cannot read this .npy"):
        read_image(payload[:-8])


@pytest.mark.parametrize("dtype", ["int8", "uint8", "int16", "uint32", "int64", "uint64", "float16", "float64"])
@pytest.mark.parametrize("byte_order", ["<", ">"])
def test_a_tiff_of_any_type_keeps_its_numbers(policy, dtype, byte_order):
    numbers = _extremes(dtype)

    read = read_image(
        tiff_bytes(numbers, byte_order=byte_order), pixel_values={"modality": "x", "dtype": dtype}, numbers=True
    )

    assert read.numbers.dtype == np.dtype(dtype) and np.array_equal(read.numbers, numbers)
    assert read.read == ImageRead(width=3, height=2)


@pytest.mark.parametrize("dtype", ["uint16", "int32", "float32"])
@pytest.mark.parametrize("compression", [None, "tiff_lzw", "tiff_adobe_deflate"])
def test_a_tiff_that_pillow_writes_keeps_its_numbers(policy, dtype, compression):
    numbers = _extremes(dtype)
    options = {"compression": compression} if compression else {}

    read = read_image(pillow_tiff_bytes(numbers, **options), numbers=True)

    assert read.numbers.dtype == np.dtype(dtype) and np.array_equal(read.numbers, numbers)


@pytest.mark.parametrize(
    "layout",
    [{"rows_per_strip": 2}, {"tile": (16, 16)}, {"big": True}, {"big": True, "tile": (16, 16)}, {"photometric": None}],
    ids=["strips", "tiles", "bigtiff", "bigtiff tiles", "no photometric tag"],
)
@pytest.mark.parametrize("byte_order", ["<", ">"])
def test_a_tiff_is_read_whatever_its_layout(policy, layout, byte_order):
    numbers = np.arange(20 * 18, dtype=np.float32).reshape(18, 20) / 7

    read = read_image(tiff_bytes(numbers, byte_order=byte_order, **layout), numbers=True)

    assert np.array_equal(read.numbers, numbers)


def test_a_compressed_tiff_that_pillow_does_not_decode_right_is_refused(policy):
    payload = tiff_bytes(np.zeros((2, 3), dtype=np.float64), compression=5)  # LZW

    with pytest.raises(ValueError, match="only uncompressed"):
        read_image(payload)


# The byte order of the machine, and the other one.
_NATIVE, _SWAPPED = ("<", ">") if sys.byteorder == "little" else (">", "<")
_CODECS = {"deflate": (8, zlib.compress), "packbits": (32773, packbits)}


@pytest.mark.parametrize("codec", sorted(_CODECS))
@pytest.mark.parametrize("dtype", ["int16", "int32", "float32"])
def test_a_compressed_tiff_whose_numbers_pillow_would_swap_is_refused(policy, dtype, codec):
    """Pillow gives back the numbers of such a file with their bytes swapped: the server refuses it."""
    compression, encode = _CODECS[codec]
    payload = tiff_bytes(_extremes(dtype), byte_order=_SWAPPED, compression=compression, encode=encode)

    with pytest.raises(ValueError, match=f"this TIFF of {dtype} numbers only uncompressed"):
        read_image(payload, pixel_values={"modality": "depth", "dtype": dtype})


@pytest.mark.parametrize("codec", sorted(_CODECS))
@pytest.mark.parametrize(
    ("dtype", "byte_order"),
    [("int16", _NATIVE), ("int32", _NATIVE), ("float32", _NATIVE), ("uint16", _NATIVE), ("uint16", _SWAPPED)],
    ids=["int16", "int32", "float32", "uint16", "uint16 of the other byte order"],
)
def test_a_compressed_tiff_that_pillow_decodes_right_keeps_its_numbers(policy, dtype, byte_order, codec):
    compression, encode = _CODECS[codec]
    numbers = _extremes(dtype)

    read = read_image(tiff_bytes(numbers, byte_order=byte_order, compression=compression, encode=encode), numbers=True)

    assert read.numbers.dtype == np.dtype(dtype) and np.array_equal(read.numbers, numbers)


def test_a_uint32_tiff_above_2_31_is_not_read_as_signed(policy):
    numbers = np.array([[2**31, 2**32 - 1], [0, 7]], dtype=np.uint32)

    read = read_image(tiff_bytes(numbers))

    assert read.numbers.tolist() == [[2**31, 2**32 - 1], [0, 7]]
    assert read.range == (0, 2**32 - 1)


@pytest.mark.parametrize(
    ("payload", "declared", "found"),
    [
        (lambda: npy_bytes(np.zeros((2, 2), dtype=np.float32)), "uint16", "float32"),
        (lambda: png_bytes(np.zeros((2, 2), dtype=np.uint16)), "float32", "uint16"),
        (lambda: tiff_bytes(np.zeros((2, 2), dtype=np.int16)), "uint16", "int16"),
        (lambda: npy_bytes(np.zeros((2, 2), dtype=np.uint8)), "int8", "uint8"),
    ],
)
def test_a_value_image_of_another_type_than_the_declared_one_is_refused(policy, payload, declared, found):
    with pytest.raises(ValueError, match=f"holds {found} numbers.*declare {declared}"):
        read_image(payload(), pixel_values={"modality": "depth", "dtype": declared})


def test_a_gray_8_bit_png_is_a_value_image_only_where_its_type_is_declared(policy):
    numbers = np.array([[10, 20], [30, 40]], dtype=np.uint8)
    payload = png_bytes(numbers)

    declared = read_image(payload, pixel_values={"modality": "mask", "dtype": "uint8"})
    assert declared.is_value_image and declared.range == (10, 40)
    assert _gray(declared).tolist() == [[0, 85], [170, 255]]

    for pixel_values in [None, DEPTH]:  # undeclared, or declared of another type: an ordinary image
        ordinary = read_image(payload, pixel_values=pixel_values)
        assert not ordinary.is_value_image
        assert ordinary.image.tobytes() == convert_string_to_image(payload).tobytes()


@pytest.mark.parametrize("media_type", ["application/x-npy", "application/octet-stream", "image/png", "image/x-npy"])
def test_a_npy_is_known_by_its_bytes_whatever_its_data_uri_says(policy, media_type):
    numbers = np.array([[1.0, 2.0]], dtype=np.float32)

    read = read_image(data_uri(npy_bytes(numbers), media_type), numbers=True)

    assert read.numbers.tolist() == [[1.0, 2.0]]


def test_a_value_image_is_read_from_a_path_under_the_media_root(policy, tmp_path):
    numbers = np.array([[1, 2], [3, 4]], dtype=np.int32)
    (tmp_path / "depth.npy").write_bytes(npy_bytes(numbers))
    (tmp_path / "depth.tif").write_bytes(tiff_bytes(numbers))

    assert read_image(str(tmp_path / "depth.npy"), numbers=True).numbers.tolist() == [[1, 2], [3, 4]]
    assert read_image(tmp_path / "depth.tif", numbers=True).numbers.tolist() == [[1, 2], [3, 4]]


_FILES = {
    "depth.npy": (lambda: npy_bytes(np.array([[np.nan, 1.5], [2.5, -4.0]], dtype=np.float32)), "float32"),
    "depth.png": (lambda: png_bytes(np.array([[0, 1000], [65535, 7]], dtype=np.uint16)), "uint16"),
    "depth-f64.tif": (lambda: tiff_bytes(np.array([[0.5, -1e300], [1e300, 2.0]])), "float64"),
    "depth-i8.tif": (lambda: tiff_bytes(np.array([[-128, 127], [0, -1]], dtype=np.int8)), "int8"),
    "depth-u32.tiff": (lambda: tiff_bytes(np.array([[2**31, 2**32 - 1], [0, 1]], dtype=np.uint32)), "uint32"),
    "depth-mm.tif": (lambda: tiff_bytes(np.arange(4, dtype=np.int16).reshape(2, 2), byte_order=">"), "int16"),
    "depth-tiled.tif": (lambda: tiff_bytes(np.arange(4, dtype=np.uint64).reshape(2, 2), tile=(16, 16)), "uint64"),
    "depth-lzw.tif": (lambda: pillow_tiff_bytes(np.eye(2, dtype=np.float32), compression="tiff_lzw"), "float32"),
}


@pytest.mark.parametrize("name", sorted(_FILES))
def test_a_value_image_reads_alike_from_its_file_and_from_its_bytes(policy, tmp_path, name):
    payload, dtype = _FILES[name]
    (tmp_path / name).write_bytes(payload())
    pixel_values = {"modality": "depth", "dtype": dtype}

    from_file = read_image(tmp_path / name, pixel_values=pixel_values)
    from_bytes = read_image(payload(), pixel_values=pixel_values)

    assert from_file.numbers.dtype == np.dtype(dtype)
    assert np.array_equal(from_file.numbers, from_bytes.numbers, equal_nan=True)
    assert from_file.read == from_bytes.read and from_file.read.width == 2 and from_file.read.height == 2
    assert from_file.image.tobytes() == from_bytes.image.tobytes()


def test_a_data_uri_of_another_type_is_not_read(policy):
    with pytest.raises(ValueError):
        read_image(data_uri(npy_bytes(np.zeros((2, 2))), "text/plain"))


@pytest.mark.parametrize(
    ("numbers", "expected"),
    [
        (np.full((2, 2), 7, dtype=np.uint16), (7, 8)),
        (np.full((2, 2), np.nan, dtype=np.float32), (0.0, 1.0)),
        (np.full((2, 2), 2**53 + 1, dtype=np.uint64), (2**53 + 1, 2**53 + 2)),
        (
            np.full((1, 1), np.finfo(np.float64).max),
            (math.nextafter(np.finfo(np.float64).max, 0), 1.7976931348623157e308),
        ),
    ],
    ids=["constant", "no valid value", "constant uint64 above 2^53", "largest float64"],
)
def test_a_frame_without_two_values_still_has_a_range(policy, numbers, expected):
    read = read_image(npy_bytes(numbers))

    assert read.range == expected
    assert [type(end) for end in read.range] == [type(end) for end in expected]


# --- Videos ---------------------------------------------------------------------------------------


def _frame(*values, dtype=np.float32) -> bytes:
    return npy_bytes(np.array([values], dtype=dtype))


def test_a_video_with_a_range_reads_every_frame_on_it(policy):
    video = VideoReader(pixel_values=DEPTH, range=[0, 10])

    reads = [video.read(_frame(*values, dtype=np.uint16)) for values in [(0, 5), (2, 2), (10, 20)]]

    assert [read.range for read in reads] == [(0, 10)] * 3
    assert video.range == (0, 10)
    assert video.media == [ImageRead(range=(0, 10), width=2, height=1)] * 3


def test_a_video_without_a_range_takes_the_one_of_its_first_frame_of_two_values(policy):
    video = VideoReader()
    frames = [_frame(3.0, 3.0), _frame(np.nan, np.nan), _frame(1.0, 2.0), _frame(5.0, 5.0), _frame(0.0, 9.0)]

    reads = [video.read(frame) for frame in frames]

    # Each frame before the first of two values on its own, that one and every later one on its range.
    assert [read.range for read in reads] == [(3.0, 4.0), (0.0, 1.0), (1.0, 2.0), (1.0, 2.0), (1.0, 2.0)]
    assert video.range == (1.0, 2.0)
    assert [entry.range for entry in video.media] == [read.range for read in reads]
    assert _gray(reads[4]).tolist() == [[0, 255]]


def test_a_video_whose_frames_hold_no_two_values_has_no_range(policy):
    video = VideoReader()

    video.read(_frame(3.0, 3.0))
    video.read(_frame(np.nan, 4.0))

    assert video.range is None
    assert [entry.range for entry in video.media] == [(3.0, 4.0), (4.0, 5.0)]


def test_a_video_of_ordinary_frames_reports_nothing(policy):
    video = VideoReader(pixel_values=DEPTH)

    read = video.read(jpeg_bytes())

    assert read.image.tobytes() == convert_string_to_image(jpeg_bytes()).tobytes()
    assert video.range is None and video.media == [ImageRead()]


def test_a_video_read_as_numbers_takes_no_range(policy):
    video = VideoReader(range=[0, 10], numbers=True)

    read = video.read(_frame(1.0, 2.0))

    assert read.image is None and read.numbers.tolist() == [[1.0, 2.0]]
    assert video.range is None and video.media == [ImageRead(width=2, height=1)]


# --- Folders of frames ----------------------------------------------------------------------------


def _touch(folder, *names):
    for name in names:
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"")


def test_a_folder_of_ordinary_frames_leaves_its_value_images_out(tmp_path):
    _touch(tmp_path, "00002.jpg", "00001.png", "00001.npy", "00003.tif", "notes.txt")

    assert [path.name for path in list_frames(tmp_path)] == ["00001.png", "00002.jpg"]


def test_a_folder_of_value_images_has_them_as_its_frames(tmp_path):
    _touch(tmp_path, "00002.tiff", "00001.npy", "00003.tif", "notes.txt")

    assert [path.name for path in list_frames(tmp_path)] == ["00001.npy", "00002.tiff", "00003.tif"]


def test_a_frame_of_two_value_files_makes_the_folder_unreadable(tmp_path):
    _touch(tmp_path, "00001.npy", "00001.tif", "00002.npy")

    with pytest.raises(ValueError, match="00001"):
        list_frames(tmp_path)


def test_a_model_names_the_ordinary_images_it_reads_and_may_look_into_subfolders(tmp_path):
    _touch(tmp_path, "a/00001.jpg", "a/00002.png", "b/00001.npy", "c/00001.tif")

    def names(frames):
        return [path.relative_to(tmp_path).as_posix() for path in frames]

    assert list_frames(tmp_path) == []
    assert names(list_frames(tmp_path, image_suffixes=(".jpg",), recursive=True)) == ["a/00001.jpg"]
    # Frames of one name in two subfolders are two frames.
    assert names(list_frames(tmp_path / "b", recursive=True)) == ["b/00001.npy"]


def test_a_folder_of_ordinary_images_that_the_model_does_not_read_gives_it_no_frame(tmp_path):
    _touch(tmp_path, "00001.png", "00001.npy")

    assert list_frames(tmp_path, image_suffixes=(".jpg",)) == []
