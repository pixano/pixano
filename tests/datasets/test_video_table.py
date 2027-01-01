# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The table of the videos holds their files as blobs, which nothing compacts (DATA-22, DATA-23, DATA-83)."""

import struct
from pathlib import Path

import pyarrow as pa
import pytest
from typer.testing import CliRunner

from pixano.cli import app as command_line
from pixano.datasets import Dataset, DatasetInfo
from pixano.datasets.io.testing import create_dataset
from pixano.schemas import BBox, Image, Record, Video
from tests.fixtures.videos import make_video, needs_ffmpeg, video_row


pytestmark = needs_ffmpeg


@pytest.fixture
def dataset(tmp_path: Path) -> Dataset:
    info = DatasetInfo(name="episodes", record=Record, bbox=BBox, views={"front": Video, "still": Image})
    dataset = create_dataset(tmp_path / "library" / "episodes", info)
    dataset.add_records({"records": [Record(id="r0")]})
    return dataset


def _read(dataset: Dataset, video_id: str, column: str = "raw_bytes") -> bytes | None:
    video = dataset.open_video_file("videos", video_id, column)
    return None if video is None else video.file.readall()


def _formats(dataset: Dataset, table: str) -> set[tuple[int, int]]:
    """The versions of the format that the files of a table are in, as each says at its end."""
    files = (dataset.path / "db" / f"{table}.lance" / "data").glob("*.lance")
    return {struct.unpack("<HH4s", file.read_bytes()[-8:])[:2] for file in files}


def _blobs(dataset: Dataset) -> set[Path]:
    return set((dataset.path / "db" / "videos.lance").rglob("*.blob"))


def test_only_the_videos_are_stored_as_blobs(dataset: Dataset) -> None:
    dataset.add_records({"images": [Image(id="i0", record_id="r0", logical_name="still", raw_bytes=b"image")]})
    dataset.add_records({"videos": [video_row("v0", raw_bytes=make_video())]})

    assert dataset.open_table("videos").blob_columns() == ["raw_bytes", "playback_bytes"]
    assert dataset.open_table("videos").schema.field("keyframe_distance").type == pa.int32()
    assert _formats(dataset, "videos") == {(2, 2)}
    for table in sorted(set(dataset.info.tables) - {"videos"}):
        assert not dataset.open_table(table).blob_columns()
    # What the files of the format 2.0 say of it.
    assert _formats(dataset, "records") == _formats(dataset, "images") == {(0, 3)}


@pytest.mark.parametrize("write", ["add_data", "add_records", "update_data", "merge_records", "merge_arrow"])
def test_every_way_to_write_a_video_keeps_its_bytes(dataset: Dataset, write: str) -> None:
    rows = [
        video_row("v0", raw_bytes=make_video(), playback_bytes=b"copy", timestamps_ns=[0, 40_000_000]),
        video_row("v1", uri="https://example.com/v1.mp4"),
    ]
    match write:
        case "add_data" | "update_data":
            getattr(dataset, write)("videos", rows)
        case "add_records" | "merge_records":
            getattr(dataset, write)({"videos": rows})
        case "merge_arrow":
            arrow = pa.Table.from_pylist([row.model_dump() for row in rows], schema=Video.to_arrow_schema())
            dataset.merge_records({"videos": arrow}, check_integrity="none")

    assert _read(dataset, "v0") == make_video()
    assert _read(dataset, "v0", "playback_bytes") == b"copy"
    assert _read(dataset, "v1") is None and _read(dataset, "v1", "playback_bytes") is None
    assert _read(dataset, "missing") is None
    assert dataset.videos_with_a_playback_copy("videos", ["v0", "v1"]) == {"v0"}
    # Who asks for the bytes as those of any other view gets them, and a row comes without them.
    assert dataset.get_view_binary("videos", "v0") == (make_video(), "mp4")
    stored = dataset.get_data("videos", ids="v0")
    assert (stored.raw_bytes, stored.playback_bytes, stored.timestamps_ns) == (b"", None, [0, 40_000_000])


def test_an_update_replaces_the_bytes(dataset: Dataset) -> None:
    dataset.add_records({"videos": [video_row("v0", raw_bytes=make_video())]})

    dataset.update_data("videos", [video_row("v0", raw_bytes=make_video(seed=1))])

    assert _read(dataset, "v0") == make_video(seed=1)
    assert dataset.count_rows_where("videos") == 1


def test_the_command_that_compacts_a_dataset_leaves_the_videos(dataset: Dataset, tmp_path: Path) -> None:
    for index in range(4):
        dataset.add_records(
            {"records": [Record(id=f"more{index}")], "videos": [video_row(f"v{index}", raw_bytes=make_video())]}
        )
    dataset.create_scalar_indexes(tables=["videos"])
    dataset.add_records({"videos": [video_row("late", raw_bytes=make_video())]})
    dataset.delete_data("videos", ["v0"])
    before = _blobs(dataset)
    assert len(before) == 5

    done = CliRunner().invoke(command_line, ["data", "optimize", str(tmp_path), "episodes"])

    assert done.exit_code == 0, done.output
    assert _blobs(dataset) == before
    videos, records = dataset.open_latest_table("videos"), dataset.open_latest_table("records")
    assert videos.stats()["fragment_stats"]["num_fragments"] == 4
    assert records.stats()["fragment_stats"]["num_fragments"] == 1
    assert videos.index_stats("id_idx").num_unindexed_rows == 0
    assert _read(dataset, "late") == make_video()
