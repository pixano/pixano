# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

import io
import json
from pathlib import Path

import numpy as np
import PIL.Image
import pytest

from pixano.datasets import Dataset, DatasetInfo
from pixano.datasets.io import ImportSpec, JobStateError, SpecValidationError, analyze
from pixano.datasets.io.engine import _stamp_image_previews, replay_journals, state_dir
from pixano.datasets.io.errors import MediaResolutionError
from pixano.datasets.io.testing import catalogue_of, create_dataset, import_dataset, import_engine, open_dataset
from pixano.datasets.pixel_values import PixelValueSpec
from pixano.datasets.utils.errors import DatasetIntegrityError, DatasetNotFoundError, NameTakenError
from pixano.datasets.workspaces import WorkspaceType
from pixano.schemas import Image, Record
from tests.assets.sample_data.metadata import IMAGE_JPG_ASSET_URL
from tests.datasets._today_pictures import stored_preview
from tests.datasets._value_image_files import pixels_of, save_npy, write_tiff
from tests.datasets.io._toy_importer import ToyImporter


def _spec(name: str = "toy_ds", mode: str = "create", namespace: str = "toy") -> ImportSpec:
    return ImportSpec.model_validate(
        {
            "dataset": {"name": name, "workspace": "image"},
            "format": "toy",
            "mode": mode,
            "ids": {"namespace": namespace},
        }
    )


def _import(data_dir: Path, importer: ToyImporter, spec: ImportSpec, **engine_kwargs):
    engine = import_engine(data_dir, **engine_kwargs) if engine_kwargs else None
    return import_dataset("unused-source", data_dir, spec, importer=importer, engine=engine)


class TestFreshBuild:
    def test_create_end_to_end(self, tmp_path: Path):
        result = _import(tmp_path, ToyImporter(num_records=10, batch_size=4), _spec())

        assert result.table_counts == {"records": 10, "images": 10, "entities": 10}
        assert result.storage_mode == "embedded"

        dataset = open_dataset(result.dataset_path)
        assert dataset.open_table("records").count_rows() == 10
        assert dataset.info.storage_mode == "embedded"
        record_indices = {c for index in dataset.open_table("records").list_indices() for c in index.columns}
        assert "id" in record_indices

        record = catalogue_of(tmp_path / "library").find_import(dataset.incarnation, result.job_id)
        assert record is not None
        assert (record.format, record.table_counts, record.versions_before) == ("toy", result.table_counts, None)
        assert {path.name for path in result.dataset_path.iterdir()} <= {"db", "media"}, "no file describes it"

        # No staging/ledger leftovers.
        assert not any((state_dir(tmp_path) / "staging").glob("*")), "staging must be empty after promotion"

    def test_create_refuses_existing(self, tmp_path: Path):
        _import(tmp_path, ToyImporter(num_records=2), _spec())
        with pytest.raises(NameTakenError, match="toy_ds"):
            _import(tmp_path, ToyImporter(num_records=2), _spec())

    def test_multi_flush_and_checkpoints(self, tmp_path: Path):
        checkpoints: list[dict] = []
        result = _import(
            tmp_path,
            ToyImporter(num_records=20, batch_size=4),
            _spec(),
            flush_rows=9,
            checkpoint=lambda cursor, counts: checkpoints.append(dict(cursor)),
        )
        assert result.table_counts["records"] == 20
        assert len(checkpoints) >= 2  # several committed flush boundaries

    def test_cross_flush_duplicate_id_detected(self, tmp_path: Path):
        importer = ToyImporter(num_records=12, batch_size=3, duplicate_record_ordinal=0)
        with pytest.raises(DatasetIntegrityError, match="Duplicate id"):
            _import(tmp_path, importer, _spec(), flush_rows=6)
        assert catalogue_of(tmp_path / "library").list_datasets() == []
        assert not list((tmp_path / "library").glob("[!.]*")), "failed build must not reach the library"

    def test_uri_media_census(self, tmp_path: Path):
        result = _import(tmp_path, ToyImporter(num_records=4, media="uri"), _spec())
        assert result.storage_mode == "filesystem"

    def test_cancel_cleans_staging(self, tmp_path: Path):
        with pytest.raises(JobStateError, match="cancelled"):
            _import(
                tmp_path,
                ToyImporter(num_records=32, batch_size=4),
                _spec(),
                flush_rows=4,
                cancel_check=lambda: True,
            )
        assert catalogue_of(tmp_path / "library").list_datasets() == []
        assert not any((state_dir(tmp_path) / "staging").glob("*"))


class TestOverwrite:
    def test_overwrite_replaces_dataset(self, tmp_path: Path):
        _import(tmp_path, ToyImporter(num_records=5), _spec())
        result = _import(tmp_path, ToyImporter(num_records=3), _spec(mode="overwrite"))

        dataset = open_dataset(result.dataset_path)
        assert dataset.open_table("records").count_rows() == 3
        assert not any((state_dir(tmp_path) / "trash").glob("*")), "trash must be emptied after the swap"
        assert not any((state_dir(tmp_path) / "journal").glob("*.json")), "journal must be cleared"


class TestAddMode:
    def test_add_is_idempotent_and_journaled(self, tmp_path: Path):
        _import(tmp_path, ToyImporter(num_records=6), _spec())

        first = _import(tmp_path, ToyImporter(num_records=6), _spec(mode="add"))
        second = _import(tmp_path, ToyImporter(num_records=6), _spec(mode="add"))

        dataset = open_dataset(first.dataset_path)
        assert dataset.open_table("records").count_rows() == 6  # re-running converges, never duplicates

        catalogue = catalogue_of(tmp_path / "library")
        for result in (first, second):
            record = catalogue.find_import(dataset.incarnation, result.job_id)
            assert record is not None and record.versions_before is not None and record.versions_after is not None
            assert record.versions_before["records"] >= 1

    def test_add_requires_existing_dataset(self, tmp_path: Path):
        with pytest.raises(DatasetNotFoundError, match="toy_ds"):
            _import(tmp_path, ToyImporter(num_records=2), _spec(mode="add"))


def _depth_source(root: Path, dtype: str, stems: tuple[str, ...]) -> Path:
    """A JSONL source of one view of depth, each image a `.npy` of the type given."""
    split = root / "train"
    split.mkdir(parents=True)
    for stem in stems:
        save_npy(split / f"{stem}.npy", pixels_of(dtype))
    lines = "".join(json.dumps({"id": stem, "views": {"depth": f"{stem}.npy"}}) + "\n" for stem in stems)
    (split / "metadata.jsonl").write_text(lines, encoding="utf-8")
    return root


def _depth_spec(mode: str, pixel_values: dict | None) -> ImportSpec:
    view: dict = {"kind": "image"}
    if pixel_values is not None:
        view["pixel_values"] = pixel_values
    return ImportSpec.model_validate(
        {
            "format": "pixano_jsonl",
            "mode": mode,
            "dataset": {"name": "depth", "workspace": "image"},
            "schema": {"views": {"depth": view}},
        }
    )


class TestAddChecksImagesAgainstTheDataset:
    """An add import that declares no pixel values checks its images against the dataset's (IO-126, IO-145)."""

    DEPTH = {"modality": "depth", "dtype": "uint16"}

    def test_another_type_is_refused_at_analyze(self, tmp_path: Path):
        import_dataset(
            _depth_source(tmp_path / "first", "uint16", ("a",)), tmp_path / "data", _depth_spec("create", self.DEPTH)
        )
        source = _depth_source(tmp_path / "second", "float32", ("b",))

        plan = analyze(source, _depth_spec("add", None), catalogue=catalogue_of(tmp_path / "data" / "library"))

        finding = plan.report.findings["pixel_type_mismatch"]
        assert finding.suggestion == (
            "'b.npy' holds float32 numbers, and its view declares uint16: the import refuses it. Save it as uint16 "
            "numbers, since a dataset keeps the pixel values of its views."
        )

    def test_another_type_is_refused_with_the_same_advice_when_it_declares_the_datasets_pixel_values(
        self, tmp_path: Path
    ):
        """An add import that declares the dataset's pixel values cannot declare others either (IO-126)."""
        import_dataset(
            _depth_source(tmp_path / "first", "uint16", ("a",)), tmp_path / "data", _depth_spec("create", self.DEPTH)
        )
        source = _depth_source(tmp_path / "second", "float32", ("b",))

        plan = analyze(source, _depth_spec("add", self.DEPTH), catalogue=catalogue_of(tmp_path / "data" / "library"))

        assert plan.report.findings["pixel_type_mismatch"].suggestion == (
            "'b.npy' holds float32 numbers, and its view declares uint16: the import refuses it. Save it as uint16 "
            "numbers, since a dataset keeps the pixel values of its views."
        )

    def test_another_type_is_refused_at_ingest(self, tmp_path: Path):
        """The engine gives the importer the dataset's pixel values, whatever the plan saw."""
        import_dataset(
            _depth_source(tmp_path / "first", "uint16", ("a",)), tmp_path / "data", _depth_spec("create", self.DEPTH)
        )
        source = _depth_source(tmp_path / "second", "float32", ("b",))
        plan = analyze(source, _depth_spec("add", None))  # without the catalogue, it knows no dataset
        assert plan.report.is_valid, plan.report.findings

        with pytest.raises(
            MediaResolutionError,
            match=r"^'b\.npy' holds float32 numbers, and its view declares uint16: save it as uint16 numbers, since a "
            r"dataset keeps the pixel values of its views\.$",
        ):
            import_dataset(source, tmp_path / "data", _depth_spec("add", None), plan=plan)

    def test_images_of_the_declared_type_are_added(self, tmp_path: Path):
        import_dataset(
            _depth_source(tmp_path / "first", "uint16", ("a",)), tmp_path / "data", _depth_spec("create", self.DEPTH)
        )

        result = import_dataset(
            _depth_source(tmp_path / "second", "uint16", ("b",)), tmp_path / "data", _depth_spec("add", None)
        )

        dataset = open_dataset(result.dataset_path)
        assert dataset.open_table("images").count_rows() == 2
        assert dataset.info.pixel_values["depth"].dtype == "uint16"


class TestLibraryGlobHardening:
    def test_workspace_flows_through(self, tmp_path: Path):
        result = _import(tmp_path, ToyImporter(num_records=2), _spec())
        assert open_dataset(result.dataset_path).info.workspace == WorkspaceType.IMAGE


class TestConcurrencyOptimizations:
    def test_import_creates_filter_indexes(self, tmp_path):
        spec = ImportSpec.model_validate({"dataset": {"name": "idx", "workspace": "image"}})
        result = import_dataset(tmp_path / "src", tmp_path / "data", spec, importer=ToyImporter(num_records=3))
        dataset = open_dataset(result.dataset_path)
        table = dataset.open_table("images")
        indexed = {c for i in table.list_indices() for c in (getattr(i, "columns", None) or [])}
        assert {"id", "record_id"} <= indexed
        # standard filter columns present in the schema are indexed too
        assert "record_id" in indexed

    def test_sequence_frames_only_first_frame_gets_a_preview(self, tmp_path):
        import io as io_module

        import PIL.Image

        from pixano.datasets.io.engine import _stamp_image_previews
        from pixano.schemas import Record, SequenceFrame

        library = tmp_path / "lib"
        info = DatasetInfo(name="seq", record=Record, views={"cam": SequenceFrame})
        dataset = create_dataset(library / "seq", info)

        buffer = io_module.BytesIO()
        PIL.Image.new("RGB", (32, 32), (1, 2, 3)).save(buffer, "JPEG")
        blob = buffer.getvalue()
        rows = [
            SequenceFrame(
                id=f"f{i}",
                record_id="r",
                logical_name="cam",
                uri="",
                raw_bytes=blob,
                width=32,
                height=32,
                format="JPEG",
                frame_index=i,
                timestamp=i / 10,
            )
            for i in range(5)
        ]
        _stamp_image_previews(dataset, "sequence_frames", rows)
        assert rows[0].preview  # the grid's poster frame
        assert all(not row.preview for row in rows[1:])  # no per-frame GIL burn


# 2 rows of 3 uint16 numbers, 1 to 6.
SMALL_DEPTH = Path(__file__).parents[2] / "assets" / "depth_images" / "000934.png"


def _preview_grays(preview: bytes) -> list[list[int]]:
    thumb = PIL.Image.open(io.BytesIO(preview))
    assert thumb.format == "PNG" and thumb.mode == "L"
    return np.asarray(thumb).tolist()


def _npy_bytes(pixels: np.ndarray) -> bytes:
    buffer = io.BytesIO()
    np.save(buffer, pixels)
    return buffer.getvalue()


class TestPreviewsOfValueImages:
    """The import paints the preview of a value image in gray, on the range of its view (DATA-61, DATA-63)."""

    DECLARED = PixelValueSpec(modality="depth", dtype="uint16", default_display_range=(2, 4), invalid_values=(6,))

    def _stamp(self, tmp_path: Path, rows: list[tuple[str, bytes]]) -> list[Image]:
        info = DatasetInfo(
            name="depth", record=Record, views={"depth": Image, "rgb": Image}, pixel_values={"depth": self.DECLARED}
        )
        dataset = create_dataset(tmp_path / "depth", info)
        images = [
            Image(id=f"i{index}", record_id="r", logical_name=view, raw_bytes=raw_bytes, format="PNG")
            for index, (view, raw_bytes) in enumerate(rows)
        ]
        _stamp_image_previews(dataset, "images", images)
        return images

    def test_on_the_display_range_of_its_view(self, tmp_path: Path):
        raw_bytes = SMALL_DEPTH.read_bytes()

        depth, rgb = self._stamp(tmp_path, [("depth", raw_bytes), ("rgb", raw_bytes)])

        # 2 and below black, 4 and above white, the invalid value 6 black.
        assert _preview_grays(depth.preview) == [[0, 0, 128], [255, 255, 0]]
        # In a view that declares none: on its automatic range, 1 to 6.
        assert _preview_grays(rgb.preview) == [[0, 51, 102], [153, 204, 255]]
        assert depth.preview_format == rgb.preview_format == "png"

    def test_a_file_of_another_type_takes_its_automatic_range(self, tmp_path: Path):
        float_pixels = np.array([[1, 2, 3], [4, 5, 6]], dtype=np.float32)

        (depth,) = self._stamp(tmp_path, [("depth", _npy_bytes(float_pixels))])

        # Neither the display range nor the invalid value 6 of the uint16 view applies (DATA-64).
        assert _preview_grays(depth.preview) == [[0, 51, 102], [153, 204, 255]]

    def test_a_value_image_that_cannot_be_decoded_gets_no_preview(self, tmp_path: Path):
        raw_bytes = write_tiff(tmp_path / "a.tif", pixels_of("uint32"), compression=5).read_bytes()

        (rgb,) = self._stamp(tmp_path, [("rgb", raw_bytes)])

        assert (rgb.preview, rgb.preview_format) == (b"", "")

    def test_an_ordinary_image_keeps_its_preview(self, tmp_path: Path):
        raw_bytes = IMAGE_JPG_ASSET_URL.read_bytes()
        with PIL.Image.open(io.BytesIO(raw_bytes)) as pil_image:
            expected = stored_preview(pil_image)

        rows = self._stamp(tmp_path, [("depth", raw_bytes), ("rgb", raw_bytes)])

        assert [row.preview for row in rows] == [expected, expected]


def _npy_source(root: Path, stems: tuple[str, ...], pixels: np.ndarray) -> Path:
    """A JSONL source of one view of depth, each image a `.npy` of these pixels."""
    split = root / "train"
    split.mkdir(parents=True)
    for stem in stems:
        np.save(split / f"{stem}.npy", pixels)
    lines = "".join(json.dumps({"id": stem, "views": {"depth": f"{stem}.npy"}}) + "\n" for stem in stems)
    (split / "metadata.jsonl").write_text(lines, encoding="utf-8")
    return root


class TestAnImportPaintsItsPreviews:
    """The previews that an import stamps take the pixel values that their view has in the dataset."""

    DEPTH = {"modality": "depth", "dtype": "uint16", "default_display_range": [0, 400]}
    PIXELS = np.array([[100, 200, 300], [400, 500, 0]], dtype=np.uint16)
    # On 0 to 400. On its automatic range, 0 to 500, it would be [[51, 102, 153], [204, 255, 0]].
    GRAYS = [[64, 128, 191], [255, 255, 0]]

    def test_on_the_pixel_values_that_it_declares(self, tmp_path: Path):
        result = import_dataset(
            _npy_source(tmp_path / "first", ("a",), self.PIXELS), tmp_path / "data", _depth_spec("create", self.DEPTH)
        )

        (row,) = open_dataset(result.dataset_path).get_data("images", limit=10)
        assert row.format == "NPY" and _preview_grays(row.preview) == self.GRAYS

    def test_an_add_import_that_declares_none_paints_on_the_datasets(self, tmp_path: Path):
        import_dataset(
            _npy_source(tmp_path / "first", ("a",), self.PIXELS), tmp_path / "data", _depth_spec("create", self.DEPTH)
        )

        result = import_dataset(
            _npy_source(tmp_path / "second", ("b",), self.PIXELS), tmp_path / "data", _depth_spec("add", None)
        )

        rows = open_dataset(result.dataset_path).get_data("images", limit=10)
        assert len(rows) == 2
        assert [_preview_grays(row.preview) for row in rows] == [self.GRAYS, self.GRAYS]
