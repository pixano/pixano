# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The mosaic of a dataset, which the commits that write its images make (`make_preview`, DATA-72): a value image
takes its place in gray, painted on the range of its view (DATA-61, DATA-63), and an ordinary image as it always
has."""

import io
import json
from pathlib import Path

import numpy as np
import PIL.Image
import pytest

from pixano.datasets import Dataset, DatasetInfo
from pixano.datasets.io import ImportSpec
from pixano.datasets.io.testing import catalogue_of, create_dataset, import_dataset
from pixano.datasets.pixel_values import PixelValueSpec
from pixano.schemas import Image, Record
from tests.assets.sample_data.metadata import IMAGE_JPG_ASSET_URL, IMAGE_PNG_ASSET_URL
from tests.datasets._today_pictures import mosaic


# The center of each of the four places of a mosaic of 350 × 150 pixels, as (row, column).
PLACES = ((37, 87), (37, 262), (112, 87), (112, 262))
DEPTH = PixelValueSpec(modality="depth", dtype="uint16", default_display_range=(0, 400))


def _npy(pixels: np.ndarray) -> bytes:
    buffer = io.BytesIO()
    np.save(buffer, pixels)
    return buffer.getvalue()


def _dataset(path: Path, blobs: list[tuple[str, bytes]]) -> Dataset:
    """A dataset of a view `depth`, which declares uint16 numbers shown on 0 to 400, and a view `rgb`.

    Its images are written in one commit, which makes the mosaic.
    """
    info = DatasetInfo(
        name=path.name, record=Record, views={"depth": Image, "rgb": Image}, pixel_values={"depth": DEPTH}
    )
    dataset = create_dataset(path, info)
    dataset.add_records(
        {
            "records": [Record(id=f"r{index}") for index in range(len(blobs))],
            "images": [
                Image(id=f"i{index}", record_id=f"r{index}", logical_name=view, raw_bytes=blob, format="X")
                for index, (view, blob) in enumerate(blobs)
            ],
        }
    )
    return dataset


def _preview(dataset: Dataset) -> bytes:
    """The mosaic that the catalogue keeps for the library."""
    listed = catalogue_of(dataset.path.parent).describe(dataset.id)
    assert listed is not None and listed.preview
    return listed.preview


def _grays(jpeg: bytes) -> list[int]:
    """The gray of the center of each place of a mosaic."""
    image = PIL.Image.open(io.BytesIO(jpeg))
    assert image.format == "JPEG" and image.size == (350, 150)
    grays = np.asarray(image.convert("L")).astype(int)
    return [int(grays[row, column]) for row, column in PLACES]


def _halves(jpeg: bytes) -> tuple[int, int]:
    """The gray of the middle of the left half and of the right half of a mosaic of one image."""
    grays = np.asarray(PIL.Image.open(io.BytesIO(jpeg)).convert("L")).astype(int)
    return int(grays[75, 40]), int(grays[75, 310])


class TestMosaic:
    def test_a_value_image_is_painted_on_the_display_range_that_its_view_declares(self, tmp_path: Path):
        # Four flat images of 100, 200, 300 and 0, on 0 to 400.
        blobs = [("depth", _npy(np.full((30, 70), value, dtype=np.uint16))) for value in (100, 200, 300, 0)]

        dataset = _dataset(tmp_path / "library" / "depth", blobs)

        assert _grays(_preview(dataset)) == pytest.approx([64, 128, 191, 0], abs=2)

    def test_a_value_image_is_painted_on_its_automatic_range_in_a_view_that_declares_none(self, tmp_path: Path):
        # Each image is black on its left half, its smallest values, and white on its right half.
        pixels = np.zeros((30, 70), dtype=np.float32)
        pixels[:, 35:] = 1e-3

        dataset = _dataset(tmp_path / "library" / "depth", [("rgb", _npy(pixels))])

        left, right = _halves(_preview(dataset))
        assert left <= 2 and right >= 253

    def test_a_file_of_another_type_takes_its_automatic_range(self, tmp_path: Path):
        # A float32 image in the uint16 view: its values of 0 to 1 go from black to white (DATA-64).
        pixels = np.zeros((30, 70), dtype=np.float32)
        pixels[:, 35:] = 1.0

        dataset = _dataset(tmp_path / "library" / "depth", [("depth", _npy(pixels))])

        left, right = _halves(_preview(dataset))
        assert left <= 2 and right >= 253

    def test_ordinary_images_keep_their_mosaic(self, tmp_path: Path):
        gray = io.BytesIO()
        PIL.Image.fromarray((np.arange(90 * 120) % 256).astype(np.uint8).reshape(90, 120)).save(gray, format="PNG")
        blobs = [
            ("rgb", IMAGE_JPG_ASSET_URL.read_bytes()),
            ("depth", IMAGE_PNG_ASSET_URL.read_bytes()),
            ("rgb", gray.getvalue()),
            ("depth", IMAGE_JPG_ASSET_URL.read_bytes()),
        ]

        dataset = _dataset(tmp_path / "library" / "photos", blobs)

        assert _preview(dataset) == mosaic([blob for _, blob in blobs])

    def test_the_import_that_makes_the_dataset_paints_its_mosaic(self, tmp_path: Path):
        """The mosaic is made where the import puts the dataset in the library, with the view's pixel values."""
        split = tmp_path / "source" / "train"
        split.mkdir(parents=True)
        for index, value in enumerate((100, 200, 300, 0)):
            np.save(split / f"{index}.npy", np.full((30, 70), value, dtype=np.uint16))
        lines = [json.dumps({"id": f"r{index}", "views": {"depth": f"{index}.npy"}}) for index in range(4)]
        (split / "metadata.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
        view = {"kind": "image", "pixel_values": DEPTH.to_declaration()}
        spec = ImportSpec.model_validate(
            {
                "format": "pixano_jsonl",
                "dataset": {"name": "depth", "workspace": "image"},
                "schema": {"views": {"depth": view}},
            }
        )

        result = import_dataset(tmp_path / "source", tmp_path / "data", spec)

        listed = catalogue_of(tmp_path / "data" / "library").describe(result.dataset_id)
        assert listed is not None and listed.preview
        assert _grays(listed.preview) == pytest.approx([64, 128, 191, 0], abs=2)
