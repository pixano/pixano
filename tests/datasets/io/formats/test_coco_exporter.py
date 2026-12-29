# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

import json
import shutil
from pathlib import Path

import pytest

from pixano.datasets import DatasetInfo
from pixano.datasets.io import ImportSpec, export_dataset
from pixano.datasets.io.formats.coco.exporter import CocoExporter
from pixano.datasets.io.testing import create_dataset, import_dataset, open_dataset
from pixano.datasets.workspaces import WorkspaceType
from pixano.schemas import BBox, Entity, Image, Record
from tests.assets.sample_data.metadata import IMAGE_JPG_ASSET_URL
from tests.datasets.io._review_fixture import build_review_dataset


@pytest.mark.parametrize(
    "box_format,is_normalized,coords",
    [
        pytest.param("xyxy", True, [0.1, 0.2, 0.4, 0.6], id="normalized-xyxy"),
        pytest.param("xyxy", False, [10.0, 40.0, 40.0, 120.0], id="pixel-xyxy"),
        pytest.param("xywh", True, [0.1, 0.2, 0.3, 0.4], id="normalized-xywh"),
        pytest.param("xywh", False, [10.0, 40.0, 30.0, 80.0], id="pixel-xywh"),
    ],
)
def test_export_bbox_uses_pixel_xywh_without_changing_source(
    tmp_path: Path, box_format: str, is_normalized: bool, coords: list[float]
):
    dataset = create_dataset(
        tmp_path / "dataset",
        DatasetInfo(
            name="boxes",
            workspace=WorkspaceType.IMAGE,
            record=Record,
            entity=Entity,
            bbox=BBox,
            views={"image": Image},
        ),
    )
    dataset.add_records(
        {
            "records": [Record(id="record", split="train")],
            "images": [
                Image(
                    id="image",
                    record_id="record",
                    logical_name="image",
                    uri="https://example.com/image.jpg",
                    width=100,
                    height=200,
                    format="JPEG",
                )
            ],
            "entities": [Entity(id="entity", record_id="record")],
            "bboxes": [
                BBox(
                    id="bbox",
                    record_id="record",
                    view_id="image",
                    entity_id="entity",
                    coords=coords,
                    format=box_format,
                    is_normalized=is_normalized,
                )
            ],
        }
    )
    original = dataset.get_data("bboxes")[0].model_dump()

    exported = export_dataset(dataset, tmp_path / "exported", format="coco", media="uris")

    document = json.loads((exported / "instances_train.json").read_text())
    assert len(document["annotations"]) == 1
    annotation = document["annotations"][0]
    assert annotation["bbox"] == pytest.approx([10.0, 40.0, 30.0, 80.0])
    assert annotation["area"] == pytest.approx(2400.0)
    assert open_dataset(dataset.path).get_data("bboxes")[0].model_dump() == original


class TestExportByReviewStatus:
    """The COCO export reads the same review selection as the JSONL one (spec amendment 2026-10-05)."""

    @staticmethod
    def _annotations(exported: Path) -> dict[str, dict]:
        document = json.loads((exported / "instances_train.json").read_text(encoding="utf-8"))
        return {annotation["pixano_id"]: annotation for annotation in document["annotations"]}

    def test_only_selected_model_annotations_are_exported(self, tmp_path: Path):
        dataset = build_review_dataset(tmp_path / "review_ds")

        annotations = self._annotations(
            export_dataset(dataset, tmp_path / "exported", format="coco", review_statuses=["accepted"])
        )

        # One COCO annotation per entity that still has a geometry.
        assert set(annotations) == {"e_human", "e_truth", "e_accepted", "e_child", "e_mixed"}
        # e_mixed's pending box is gone; its accepted mask remains.
        assert "bbox" not in annotations["e_mixed"]
        assert "segmentation" in annotations["e_mixed"]

    def test_no_selection_exports_every_annotation(self, tmp_path: Path):
        dataset = build_review_dataset(tmp_path / "review_ds")

        annotations = self._annotations(export_dataset(dataset, tmp_path / "exported", format="coco"))

        assert {"e_pending", "e_pending_only", "e_reimported", "e_parent", "e_related"} <= set(annotations)
        assert {"bbox", "segmentation"} <= set(annotations["e_mixed"])


def test_a_file_name_is_that_of_the_file_and_the_address_is_kept(tmp_path: Path):
    """An import encodes the name of the file in the address: the export gives it back as it was."""
    (tmp_path / "source" / "cats#1").mkdir(parents=True)
    shutil.copy(IMAGE_JPG_ASSET_URL, tmp_path / "source" / "cats#1" / "a b.jpg")
    spec = {
        "schema": {"views": {"image": "image"}},
        "media": {"mode": "uri", "uri_prefix": "https://media.example.com"},
    }
    result = import_dataset(tmp_path / "source", tmp_path / "data", ImportSpec.model_validate(spec))

    exported = export_dataset(open_dataset(result.dataset_path), tmp_path / "out", format="coco", media="uris")

    (image,) = json.loads((exported / "instances_cats#1.json").read_text())["images"]
    assert (image["file_name"], image["coco_url"]) == ("a b.jpg", "https://media.example.com/cats%231/a%20b.jpg")


@pytest.mark.parametrize(
    ("uri", "name"),
    [
        ("https://example.com/a%20b.jpg", "a b.jpg"),
        ("HTTPS://example.com/a%231.jpg", "a#1.jpg"),
        ("https://example.com/get?file=a.jpg", "get?file=a.jpg"),
        ("https://example.com/cats#1/a.jpg", "a.jpg"),
        ("https://example.com/o/cats%2Fa.jpg", "cats%2Fa.jpg"),
        ("s3://bucket/a%20b.jpg", "a%20b.jpg"),
    ],
)
def test_a_name_that_no_import_encoded_is_kept(tmp_path: Path, uri: str, name: str):
    """Decoded, the names of two images could become one."""
    image = Image(id="image", record_id="record", logical_name="image", uri=uri, width=1, height=1, format="JPEG")
    assert CocoExporter(media="uris")._media_ref(image, tmp_path, "train") == name
