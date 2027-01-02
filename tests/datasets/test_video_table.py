# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The table of the videos holds their files as blobs, which nothing compacts (DATA-22, DATA-23, DATA-83)."""

import struct
from pathlib import Path
from typing import Any

import pyarrow as pa
import pytest
from typer.testing import CliRunner

from pixano.api.models import VideoResponse
from pixano.cli import app as command_line
from pixano.datasets import Dataset, DatasetInfo
from pixano.datasets.io import ImportSpec, SpecValidationError, analyze
from pixano.datasets.io.spec import reserved_video_attributes
from pixano.datasets.io.testing import create_dataset, import_dataset, import_engine, open_dataset
from pixano.schemas import BBox, Image, Record, Video
from tests.fixtures.videos import FPS, make_video, needs_ffmpeg, video_row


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
        video_row("v1", uri="https://example.com/v1.mp4", playback_bytes=b""),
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


@pytest.mark.parametrize(
    ("given", "original", "copy"),
    [
        ({"width": 9}, b"original", b"copy"),
        ({"width": 9, "raw_bytes": b"another"}, b"another", None),
        ({"width": 9, "playback_bytes": b"new copy"}, b"original", b"new copy"),
    ],
    ids=["neither file", "another original", "another copy"],
)
def test_a_write_keeps_the_files_that_it_does_not_give(
    dataset: Dataset, given: dict[str, Any], original: bytes, copy: bytes | None
) -> None:
    """But the copy of another original, which goes with it (DATA-82)."""
    row = video_row("v0", raw_bytes=b"original", playback_bytes=b"copy")
    dataset.add_records({"videos": [row]})
    lacking = {"raw_bytes", "playback_bytes"} - given.keys()
    schema = pa.schema([field for field in Video.to_arrow_schema() if field.name not in lacking])
    rows = pa.Table.from_pylist([{**row.model_dump(exclude=lacking), **given}], schema=schema)

    dataset.merge_records({"videos": rows}, check_integrity="none")

    assert (_read(dataset, "v0"), _read(dataset, "v0", "playback_bytes")) == (original, copy)
    assert dataset.get_data("videos", ids="v0").width == 9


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


class TestImport:
    """An import that embeds its videos."""

    @staticmethod
    def _source(folder: Path, seeds: range) -> Path:
        folder.mkdir()
        for seed in seeds:
            (folder / f"v{seed}.mp4").write_bytes(make_video(seed))
        return folder

    @staticmethod
    def _spec(mode: str = "create", **changes: Any) -> ImportSpec:
        spec = {
            "dataset": {"name": "episodes", "workspace": "video"},
            "mode": mode,
            "schema": {"views": {"front": {"kind": "video"}}},
            "options": {"frames": "reference"},
            "ids": {"namespace": changes.pop("namespace", mode)},
        }
        return ImportSpec.model_validate({**spec, **changes})

    @staticmethod
    def _stored(dataset: Dataset) -> list[bytes | None]:
        return sorted(_read(dataset, video.id) or b"" for video in dataset.get_data("videos"))

    def test_its_end_does_not_write_the_videos_again(self, tmp_path: Path) -> None:
        source, data_dir = self._source(tmp_path / "source", range(3)), tmp_path / "data"

        done = import_dataset(source, data_dir, self._spec(), engine=import_engine(data_dir, flush_rows=1))

        dataset = open_dataset(done.dataset_path)
        videos = sorted(make_video(seed) for seed in range(3))
        assert self._stored(dataset) == videos
        assert sum(blob.stat().st_size for blob in _blobs(dataset)) < 1.1 * sum(map(len, videos))
        assert dataset.open_table("videos").index_stats("id_idx").num_unindexed_rows == 0

    def test_its_source_is_imported_again_with_one_video_more(self, tmp_path: Path) -> None:
        """Those that the dataset holds are compared with their files, and found the same."""
        source, data_dir = self._source(tmp_path / "source", range(2)), tmp_path / "data"
        import_dataset(source, data_dir, self._spec())
        (source / "v2.mp4").write_bytes(make_video(2))

        # Without a schema, the import takes that of the dataset.
        done = import_dataset(source, data_dir, self._spec("add", namespace="create", schema=None))

        assert self._stored(open_dataset(done.dataset_path)) == sorted(make_video(seed) for seed in range(3))

    def test_an_add_is_rolled_back(self, tmp_path: Path) -> None:
        data_dir = tmp_path / "data"
        import_dataset(self._source(tmp_path / "first", range(1)), data_dir, self._spec())
        more = self._source(tmp_path / "more", range(1, 3))
        done = import_dataset(more, data_dir, self._spec("add"), job_id="add")
        assert len(self._stored(open_dataset(done.dataset_path))) == 3

        import_engine(data_dir).rollback(open_dataset(done.dataset_path), "add")

        dataset = open_dataset(done.dataset_path)
        assert self._stored(dataset) == [make_video(0)]
        assert dataset.info.storage_mode == "embedded"

    def test_it_is_resumed(self, tmp_path: Path) -> None:
        source, data_dir = self._source(tmp_path / "source", range(3)), tmp_path / "data"
        cursors: list[dict] = []

        def cut(cursor: dict, _: dict) -> None:
            cursors.append(dict(cursor))
            if len(cursors) == 2:
                raise RuntimeError("cut")

        with pytest.raises(RuntimeError, match="cut"):
            engine = import_engine(data_dir, flush_rows=1, checkpoint=cut)
            import_dataset(source, data_dir, self._spec(), engine=engine, job_id="job")
        done = import_dataset(source, data_dir, self._spec(), job_id="job", resume_cursor=cursors[-1])

        dataset = open_dataset(done.dataset_path)
        assert self._stored(dataset) == sorted(make_video(seed) for seed in range(3))
        assert done.storage_mode == dataset.info.storage_mode == "embedded"

    @staticmethod
    def _with_attribute(how: str, name: Any, **field: Any) -> dict[str, Any]:
        """The schema of a view `front` of videos that have this attribute, declared one way or the other."""
        field = field or {"type": "str", "collection": False, "required": False, "default": "00057"}
        if how == "schema":
            return {"schema": {"views": {"front": {"kind": "video", "attrs": {name: field}}}}}
        videos = {"base": "Video", "name": "CustomVideo", "fields": {name: field}}
        manifest = {"record": {"base": "Record", "fields": {}}, "views": {"front": videos}}
        return {"schema": None, "schema_manifest": manifest}

    @pytest.mark.parametrize("how", ["schema", "schema_manifest"])
    @pytest.mark.parametrize("name", ["playback_bytes", "keyframe_distance", "fps", "model_dump", "src", "created_at"])
    def test_an_attribute_under_a_name_of_pixano_is_refused(self, tmp_path: Path, how: str, name: str) -> None:
        """Its values would go in a column of Pixano's, and the videos would not be read again (DATA-84, IO-156)."""
        source, data_dir = self._source(tmp_path / "source", range(1)), tmp_path / "data"
        spec = self._spec(**self._with_attribute(how, name))

        (finding,) = analyze(source, spec).report.errors

        assert finding.code == "reserved_attribute"
        assert f"view 'front': {name}" in finding.suggestion and "another name" in finding.suggestion
        with pytest.raises(SpecValidationError, match=name):
            import_dataset(source, data_dir, spec)
        assert not list(data_dir.glob("library/*/*.lance"))

    @pytest.mark.parametrize("how", ["schema", "schema_manifest"])
    def test_no_attribute_hides_behind_a_field_of_the_answer(self, how: str) -> None:
        """Every field that the API answers of a video is refused, those that it will have later too (API-106)."""
        for name in VideoResponse.model_fields:
            spec = self._spec(**self._with_attribute(how, name))
            assert reserved_video_attributes(spec) == {"front": [name]}

    def test_a_name_that_is_no_text_is_an_error_of_the_manifest(self, tmp_path: Path) -> None:
        """YAML reads `on: ...` as a key `True`."""
        spec = self._spec(**self._with_attribute("schema_manifest", True))

        (finding,) = analyze(self._source(tmp_path / "source", range(1)), spec).report.errors

        assert finding.code == "invalid_spec" and "must be strings" in finding.suggestion

    @pytest.mark.parametrize(
        "how,name,field",
        [
            ("schema", "weather", {}),
            ("schema_manifest", "weather", {}),
            # As Pixano gives it to every video: no attribute of this dataset.
            ("schema_manifest", "fps", {"type": "float", "collection": False, "required": True}),
        ],
    )
    def test_the_other_attributes_are_kept(self, tmp_path: Path, how: str, name: str, field: dict[str, Any]) -> None:
        source = self._source(tmp_path / "source", range(1))
        spec = self._spec(**self._with_attribute(how, name, **field))

        done = import_dataset(source, tmp_path / "data", spec)

        (video,) = open_dataset(done.dataset_path).get_data("videos", limit=1)
        assert getattr(video, name) == ("00057" if name == "weather" else FPS)
