# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""IO-135: an export with `media: uris` refuses a dataset with embedded media before it writes anything."""

from pathlib import Path

import pytest

from pixano.datasets import Dataset, DatasetInfo
from pixano.datasets.io import SpecValidationError, export_dataset
from pixano.datasets.io.reader import has_embedded_media
from pixano.datasets.workspaces import WorkspaceType
from pixano.schemas import Image, Record, Video


EXPORT_FORMATS = ["pixano_jsonl", "coco"]


def _image(record_id: str, *, embedded: bool) -> Image:
    return Image(
        id=f"{record_id}-image",
        record_id=record_id,
        logical_name="image",
        uri="" if embedded else f"https://example.com/{record_id}.jpg",
        raw_bytes=b"jpeg bytes" if embedded else b"",
        width=10,
        height=10,
        format="jpeg",
    )


def _dataset(path: Path, embedded: dict[str, bool]) -> Dataset:
    """One record per split, in split order; `embedded` says which ones embed their image."""
    dataset = Dataset.create(
        path,
        DatasetInfo(name="photos", workspace=WorkspaceType.IMAGE, record=Record, views={"image": Image}),
    )
    dataset.add_records(
        {
            "records": [Record(id=split, split=split) for split in embedded],
            "images": [_image(split, embedded=is_embedded) for split, is_embedded in embedded.items()],
        }
    )
    return dataset


@pytest.mark.parametrize("export_format", EXPORT_FORMATS)
def test_an_embedded_dataset_leaves_no_destination(tmp_path: Path, export_format: str):
    dataset = _dataset(tmp_path / "dataset", {"train": True})

    with pytest.raises(SpecValidationError, match="media='files'"):
        export_dataset(dataset, tmp_path / "exported", format=export_format, media="uris")

    assert not (tmp_path / "exported").exists()


@pytest.mark.parametrize("export_format", EXPORT_FORMATS)
def test_media_met_after_uris_is_refused_before_the_first_line(tmp_path: Path, export_format: str):
    dataset = _dataset(tmp_path / "dataset", {"a_first": False, "b_second": True})

    with pytest.raises(SpecValidationError, match="media='files'"):
        export_dataset(dataset, tmp_path / "exported", format=export_format, media="uris")

    assert not (tmp_path / "exported").exists()


@pytest.mark.parametrize("export_format", EXPORT_FORMATS)
def test_an_existing_destination_is_left_as_it_was(tmp_path: Path, export_format: str):
    dataset = _dataset(tmp_path / "dataset", {"a_first": False, "b_second": True})
    destination = tmp_path / "exported"
    destination.mkdir()
    (destination / "kept.txt").write_text("kept", encoding="utf-8")

    with pytest.raises(SpecValidationError):
        export_dataset(dataset, destination, format=export_format, media="uris")

    assert [path.name for path in destination.iterdir()] == ["kept.txt"]


@pytest.mark.parametrize("export_format", EXPORT_FORMATS)
def test_a_dataset_of_uris_exports(tmp_path: Path, export_format: str):
    dataset = _dataset(tmp_path / "dataset", {"train": False})

    exported = export_dataset(dataset, tmp_path / "exported", format=export_format, media="uris")

    assert any(exported.iterdir())


@pytest.mark.parametrize("export_format", EXPORT_FORMATS)
def test_media_files_still_exports_embedded_media(tmp_path: Path, export_format: str):
    dataset = _dataset(tmp_path / "dataset", {"train": True})

    exported = export_dataset(dataset, tmp_path / "exported", format=export_format, media="files")

    assert any(path.read_bytes() == b"jpeg bytes" for path in exported.rglob("*.jpeg"))


def test_coco_refuses_media_embedded_in_a_view_it_does_not_write(tmp_path: Path):
    """COCO writes only the image view, yet IO-135 refuses a dataset with embedded media in any view."""
    dataset = Dataset.create(
        tmp_path / "dataset",
        DatasetInfo(
            name="photos_and_clips",
            workspace=WorkspaceType.IMAGE,
            record=Record,
            views={"image": Image, "clip": Video},
        ),
    )
    dataset.add_records(
        {
            "records": [Record(id="train", split="train")],
            "images": [_image("train", embedded=False)],
            "videos": [
                Video(
                    id="train-clip",
                    record_id="train",
                    logical_name="clip",
                    raw_bytes=b"mp4 bytes",
                    num_frames=1,
                    fps=1.0,
                    width=10,
                    height=10,
                    format="mp4",
                    duration=1.0,
                )
            ],
        }
    )

    with pytest.raises(SpecValidationError, match="media='files'"):
        export_dataset(dataset, tmp_path / "exported", format="coco", media="uris")

    assert not (tmp_path / "exported").exists()


@pytest.mark.parametrize(
    "embedded, expected",
    [({"train": False}, False), ({"train": True}, True), ({"a": False, "b": True}, True)],
)
def test_has_embedded_media(tmp_path: Path, embedded: dict[str, bool], expected: bool):
    assert has_embedded_media(_dataset(tmp_path / "dataset", embedded)) is expected
