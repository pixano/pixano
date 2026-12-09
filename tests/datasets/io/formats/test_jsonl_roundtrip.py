# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml
from lancedb.pydantic import FixedSizeListMixin, Vector
from pydantic import create_model

from pixano.datasets import Dataset, DatasetInfo
from pixano.datasets.dataset_schema import _serialize_table_schema
from pixano.datasets.io import (
    ImportPlan,
    ImportSpec,
    MetadataError,
    SpecValidationError,
    analyze,
    export_dataset,
    ffprobe_available,
)
from pixano.datasets.io.formats.pixano_jsonl import PixanoJsonlImporter
from pixano.datasets.io.formats.pixano_jsonl.exporter import PixanoJsonlExporter
from pixano.datasets.io.reader import RecordBundleReader
from pixano.datasets.io.spec import IdPolicy, resolve_dataset_info
from pixano.datasets.io.testing import create_dataset, import_dataset, import_engine, open_dataset
from pixano.datasets.workspaces import WorkspaceType
from pixano.schemas import BBox, BBox3D, Entity, EntityDynamicState, Image, Record, Relation, Tracklet
from tests.assets.sample_data.metadata import IMAGE_JPG_ASSET_URL
from tests.datasets.io._review_fixture import (
    DROPPED_ANNOTATIONS,
    DROPPED_ENTITIES,
    KEPT_ANNOTATIONS,
    KEPT_ENTITIES,
    KEPT_RELATIONS,
    KEPT_STATES,
    build_review_dataset,
)
from tests.datasets.io.formats.test_jsonl_importer import EXPECTED_COUNTS, NEEDS_FFPROBE, SPECS, materialize_corpus


def _sorted_ids(dataset: Dataset) -> dict[str, list[str]]:
    return {
        name: sorted(row["id"] for row in dataset.open_table(name).search().select(["id"]).limit(None).to_list())
        for name in dataset.info.tables
    }


def _import(source: Path, data_dir: Path, name: str, spec_overrides: dict | None = None) -> Dataset:
    payload = {**SPECS[name], "ids": {"namespace": name}, **(spec_overrides or {})}
    spec = ImportSpec.model_validate(payload)
    result = import_dataset(source, data_dir, spec, importer=PixanoJsonlImporter())
    return open_dataset(result.dataset_path)


def _import_by_its_own_spec(exported: Path, data_dir: Path) -> Dataset:
    """Import an export as the command line and the interface do: by the `dataset.yaml` it holds."""
    return open_dataset(
        import_dataset(exported, data_dir, ImportSpec.from_yaml(exported / "dataset.yaml")).dataset_path
    )


ROUND_TRIP_CORPORA = sorted(SPECS)


class TestGoldenRoundTrips:
    @pytest.mark.parametrize("name", ROUND_TRIP_CORPORA)
    def test_import_export_reimport_is_id_equal(self, name: str, tmp_path: Path):
        if name in NEEDS_FFPROBE and not ffprobe_available():
            pytest.skip("ffprobe not installed")

        source = materialize_corpus(name, tmp_path / "src")
        first = _import(source, tmp_path / "data1", name)

        media = "uris" if first.info.storage_mode == "filesystem" else "files"
        exported = export_dataset(first, tmp_path / "exported", media=media)

        second = _import(exported, tmp_path / "data2", name)

        assert _sorted_ids(second) == _sorted_ids(first)  # the id-equal round-trip contract (spec §5)
        for table_name, expected in EXPECTED_COUNTS[name].items():
            assert second.open_table(table_name).count_rows() == expected
        assert _sorted_ids(_import_by_its_own_spec(exported, tmp_path / "data3")) == _sorted_ids(first)

    def test_exported_yaml_is_a_valid_spec(self, tmp_path: Path):
        source = materialize_corpus("voc_like", tmp_path / "src")
        dataset = _import(source, tmp_path / "data", "voc_like")
        exported = export_dataset(dataset, tmp_path / "exported")

        spec = ImportSpec.from_yaml(exported / "dataset.yaml")
        assert spec.format == "pixano_jsonl"

        recompiled = resolve_dataset_info(spec)
        assert recompiled.tables.keys() == {table for table, ids in _sorted_ids(dataset).items() if ids}
        assert "license" in recompiled.record.model_fields  # custom attrs survive the yaml

    def test_annotation_values_survive(self, tmp_path: Path):
        source = materialize_corpus("voc_like", tmp_path / "src")
        first = _import(source, tmp_path / "data1", "voc_like")
        exported = export_dataset(first, tmp_path / "exported")
        second = _import(exported, tmp_path / "data2", "voc_like")

        original = first.get_data("bboxes")[0]
        reimported = second.get_data("bboxes")[0]
        assert reimported.coords == original.coords
        assert reimported.format == original.format
        assert reimported.is_normalized == original.is_normalized
        assert second.get_data("masks")[0].counts == first.get_data("masks")[0].counts
        assert second.get_data("records")[0].license == "voc2007"

    def test_annotation_attrs_survive(self, tmp_path: Path):
        source = materialize_corpus("mel", tmp_path / "src")
        first = _import(source, tmp_path / "data1", "mel")
        exported = export_dataset(first, tmp_path / "exported")
        second = _import(exported, tmp_path / "data2", "mel")

        original_bbox = first.get_data("bboxes")[0]
        reimported_bbox = second.get_data("bboxes")[0]
        assert reimported_bbox.annotator == original_bbox.annotator == "alice"

        original_span = first.get_data("text_spans")[0]
        reimported_span = second.get_data("text_spans")[0]
        assert reimported_span.role == original_span.role == "title"

    def test_uris_mode_refuses_embedded_dataset(self, tmp_path: Path):
        from pixano.datasets.io import SpecValidationError

        source = materialize_corpus("voc_like", tmp_path / "src")
        dataset = _import(source, tmp_path / "data", "voc_like")
        with pytest.raises(SpecValidationError, match="files"):
            export_dataset(dataset, tmp_path / "exported", media="uris")

    def test_export_includes_record_base_fields(self, tmp_path: Path):
        source = materialize_corpus("mel", tmp_path / "src")
        first = _import(source, tmp_path / "data1", "mel")

        exported = export_dataset(
            first,
            tmp_path / "exported",
            media="files",
            options={"include_record_fields": ["status", "created_at"]},
        )

        # Check the exported JSONL contains status and created_at in attrs
        jsonl_path = exported / "train" / "metadata.jsonl"
        lines = jsonl_path.read_text().strip().split("\n")
        # First line is the header, second line is the record
        record_line = json.loads(lines[1])
        assert "attrs" in record_line
        assert record_line["attrs"]["status"] == "new"
        assert "created_at" in record_line["attrs"]

        # Re-import and verify the values survive the round-trip EXACTLY —
        # including timestamps (fresh imports must not restamp created_at).
        second = _import(exported, tmp_path / "data2", "mel")
        original = first.get_data("records")[0]
        rec = second.get_data("records")[0]
        assert rec.status == original.status
        assert rec.created_at == original.created_at

    def test_export_excludes_record_base_fields_by_default(self, tmp_path: Path):
        source = materialize_corpus("mel", tmp_path / "src")
        first = _import(source, tmp_path / "data1", "mel")

        exported = export_dataset(first, tmp_path / "exported", media="files")

        # Default export should NOT include status/created_at in attrs
        jsonl_path = exported / "train" / "metadata.jsonl"
        lines = jsonl_path.read_text().strip().split("\n")
        record_line = json.loads(lines[1])
        attrs = record_line.get("attrs", {})
        assert "status" not in attrs
        assert "created_at" not in attrs

    def test_exported_yaml_contains_export_options(self, tmp_path: Path):
        source = materialize_corpus("mel", tmp_path / "src")
        dataset = _import(source, tmp_path / "data", "mel")
        exported = export_dataset(
            dataset,
            tmp_path / "exported",
            options={"include_record_fields": ["status", "created_at"]},
        )
        yaml_content = (exported / "dataset.yaml").read_text()
        assert "include_record_fields" in yaml_content
        assert "status" in yaml_content
        assert "created_at" in yaml_content

        # The exported yaml must remain a VALID import spec (the option lives
        # under `options`, never as an unknown top-level key), and the export
        # must be fully re-importable as-is — the §5 round-trip contract.
        spec = ImportSpec.from_yaml(exported / "dataset.yaml")
        assert spec.options["include_record_fields"] == ["status", "created_at"]
        second = _import(exported, tmp_path / "data2", "mel")
        assert _sorted_ids(second) == _sorted_ids(dataset)

    def test_hand_authored_timestamps_are_preserved(self, tmp_path: Path):
        import shutil
        from datetime import datetime

        from tests.assets.sample_data.metadata import IMAGE_JPG_ASSET_URL

        split = tmp_path / "src" / "train"
        split.mkdir(parents=True)
        shutil.copy(IMAGE_JPG_ASSET_URL, split / "a.jpg")
        split.joinpath("metadata.jsonl").write_text(
            '{"id": "rec_1", "attrs": {"created_at": "2020-01-02T03:04:05", "status": "validated"}, '
            '"views": {"image": "a.jpg"}}\n',
            encoding="utf-8",
        )
        spec = ImportSpec.model_validate({"format": "pixano_jsonl", "dataset": {"name": "ts", "workspace": "image"}})
        result = import_dataset(tmp_path / "src", tmp_path / "data", spec, importer=PixanoJsonlImporter())
        rec = open_dataset(result.dataset_path).get_data("records")[0]
        assert rec.created_at == datetime(2020, 1, 2, 3, 4, 5)
        assert rec.status == "validated"


class TestKindsAnExportDeclares:
    """Those it holds (API-94): every dataset has a table for every kind, and an empty one counts as absent."""

    @staticmethod
    def _import_boxes(tmp_path: Path) -> Dataset:
        """Two images with a box each, imported with the schema of their workspace, which declares keypoints too."""
        box = {"kind": "bbox", "coords": [0.1, 0.1, 0.2, 0.2], "format": "xywh", "is_normalized": True}
        lines = [
            {
                "views": {"image": {"uri": f"https://media/{name}.jpg", "width": 2, "height": 2}},
                "entities": [{"annotations": [box]}],
            }
            for name in "ab"
        ]
        split = tmp_path / "src" / "train"
        split.mkdir(parents=True)
        (split / "metadata.jsonl").write_text("\n".join(map(json.dumps, lines)), encoding="utf-8")
        spec = {"dataset": {"name": "boxes", "workspace": "image"}, "media": {"mode": "uri"}}
        return open_dataset(
            import_dataset(tmp_path / "src", tmp_path / "data", ImportSpec.model_validate(spec)).dataset_path
        )

    @staticmethod
    def _import_declaring(name: str, tmp_path: Path, **schema: object) -> Dataset:
        """A corpus imported with these parts of its schema replaced."""
        source = materialize_corpus(name, tmp_path / "src")
        return _import(source, tmp_path / "data", name, {"schema": {**SPECS[name]["schema"], **schema}})

    @staticmethod
    def _declared(exported: Path) -> DatasetInfo:
        return resolve_dataset_info(ImportSpec.from_yaml(exported / "dataset.yaml"))

    def test_a_dataset_of_boxes_alone_declares_them_alone(self, tmp_path: Path):
        dataset = self._import_boxes(tmp_path)

        exported = export_dataset(dataset, tmp_path / "exported", media="uris")

        schema = yaml.safe_load((exported / "dataset.yaml").read_text(encoding="utf-8"))["schema"]
        assert schema == {"views": {"image": {"kind": "image"}}, "annotations": ["bbox"]}
        assert _sorted_ids(_import_by_its_own_spec(exported, tmp_path / "again")) == _sorted_ids(dataset)

    def test_a_kind_added_by_hand_is_refused_before_an_add_import_writes(self, tmp_path: Path):
        """It stopped at the kind halfway, what came before it written."""
        dataset = self._import_boxes(tmp_path)
        exported = export_dataset(dataset, tmp_path / "exported", media="uris")
        metadata = exported / "train" / "metadata.jsonl"
        header, *lines = metadata.read_text(encoding="utf-8").splitlines()
        first, last = map(json.loads, lines)
        first["entities"][0]["annotations"][0]["coords"] = [0.5, 0.5, 0.2, 0.2]
        last["entities"][0]["annotations"].append({"kind": "mask", "rle": {"size": [2, 2], "counts": "04"}})
        metadata.write_text("\n".join([header, json.dumps(first), json.dumps(last)]), encoding="utf-8")

        def add_declaring(*kinds: str) -> None:
            spec_file = exported / "dataset.yaml"
            spec = yaml.safe_load(spec_file.read_text(encoding="utf-8"))
            spec = {**spec, "mode": "add", "schema": {**spec["schema"], "annotations": list(kinds)}}
            spec_file.write_text(yaml.safe_dump(spec), encoding="utf-8")
            engine = import_engine(tmp_path / "data", flush_rows=1)
            import_dataset(exported, tmp_path / "data", ImportSpec.from_yaml(spec_file), engine=engine)

        files = sorted(dataset.path.rglob("*"))
        with pytest.raises(SpecValidationError, match="does not declare mask: add to its annotations"):
            add_declaring("bbox")
        assert sorted(dataset.path.rglob("*")) == files  # a write adds some

        add_declaring("bbox", "mask")
        ids = _sorted_ids(open_dataset(dataset.path))
        assert (len(ids["bboxes"]), len(ids["masks"])) == (2, 1)

    @pytest.mark.parametrize("schema", [Tracklet, create_model("Track", __base__=Tracklet)])
    def test_a_video_dataset_without_tracklets_is_imported_back_without(self, schema: type, tmp_path: Path):
        """An import that declares `tracklet` derives them, from the frames of the masks."""
        dataset = self._import_declaring("frames_masks", tmp_path, annotations=["mask"])
        dataset.info.tracklet = schema
        ids = _sorted_ids(dataset)
        assert (len(ids["masks"]), len(ids["tracklets"])) == (3, 0)

        exported = export_dataset(dataset, tmp_path / "exported")

        assert _sorted_ids(_import_by_its_own_spec(exported, tmp_path / "again")) == ids

    def test_so_is_an_export_whose_selection_leaves_the_tracklets_out(self, tmp_path: Path):
        dataset = self._import_declaring("frames_masks", tmp_path, annotations=["mask"])
        ids = _sorted_ids(dataset)
        mask = dataset.get_data("masks")[0]
        pending = {"record_id": mask.record_id, "view_id": mask.view_id, "entity_id": "new", "source_type": "model"}
        dataset.add_records(
            {
                "entities": [Entity(id="new", record_id=mask.record_id)],
                "tracklets": [Tracklet(id="new", **pending)],
                "masks": [mask.model_copy(update={"id": "new", **pending})],
            }
        )

        exported = export_dataset(dataset, tmp_path / "exported", review_statuses=["accepted"])

        assert _sorted_ids(_import_by_its_own_spec(exported, tmp_path / "again")) == ids

    def test_tracklets_added_to_an_export_that_declares_none_are_refused(self, tmp_path: Path):
        """The import would leave them out without a word."""
        dataset = self._import_declaring("frames_masks", tmp_path, annotations=["mask"])
        exported = export_dataset(dataset, tmp_path / "exported")
        metadata = exported / "train" / "metadata.jsonl"
        header, line = metadata.read_text(encoding="utf-8").splitlines()
        record = json.loads(line)
        record["entities"][0]["tracklets"] = [{"view": "camera", "start_timestep": 0, "end_timestep": 1}]
        metadata.write_text(f"{header}\n{json.dumps(record)}\n", encoding="utf-8")
        spec = ImportSpec.from_yaml(exported / "dataset.yaml")

        assert "undeclared_kind" in analyze(exported, spec).report.findings
        unread = ImportPlan(format="pixano_jsonl")  # the plan of an analysis that did not reach the line
        with pytest.raises(MetadataError, match="no tracklet slot"):
            import_dataset(exported, tmp_path / "again", spec, plan=unread)

    def test_an_export_nobody_annotated_declares_tracklets(self, tmp_path: Path):
        """It lists no kind, so its import takes the workspace's: whoever annotates its frames gets them derived."""
        dataset = self._import_declaring("lerobot_window", tmp_path)

        assert self._declared(export_dataset(dataset, tmp_path / "exported", media="uris")).tracklet is Tracklet

    def test_a_kind_that_holds_rows_is_declared(self, tmp_path: Path):
        dataset = self._import_declaring("voc_like", tmp_path)
        (box,) = dataset.get_data("bboxes")
        of_the_object = {"id": "new", "record_id": box.record_id, "view_id": box.view_id, "entity_id": box.entity_id}
        dataset.add_records(
            {
                "bbox3ds": [BBox3D.none().model_copy(update=of_the_object)],
                "tracklets": [Tracklet(**of_the_object)],
            }
        )

        declared = self._declared(export_dataset(dataset, tmp_path / "exported"))

        assert (declared.bbox3d, declared.tracklet) == (BBox3D, Tracklet)

    def test_an_empty_kind_keeps_the_fields_it_was_declared_with(self, tmp_path: Path):
        ranked = {"attrs": {"rank": "int"}}
        kinds = {"bbox": {}, "keypoint": {}, "mask": {}, "bbox3d": ranked, "tracklet": ranked}
        dataset = self._import_declaring("voc_like", tmp_path, annotations=kinds)

        declared = self._declared(export_dataset(dataset, tmp_path / "exported"))

        assert "rank" in declared.bbox3d.model_fields
        assert "rank" in declared.tracklet.model_fields

    def test_an_object_added_as_the_export_starts_is_exported_with_its_box(self, tmp_path: Path):
        """A table opened before the records are listed would miss its rows."""
        dataset = self._import_declaring("voc_like", tmp_path)
        (entity,), (box,) = dataset.get_data("entities"), dataset.get_data("bboxes")
        added = {
            "entities": [entity.model_copy(update={"id": "new"})],
            "bboxes": [box.model_copy(update={"id": "new", "entity_id": "new"})],
        }

        class AddedMeanwhile(RecordBundleReader):
            def iter_bundles(self, *args, **kwargs):
                open_dataset(dataset.path).add_records(added)  # as another process does
                return super().iter_bundles(*args, **kwargs)

        exported = PixanoJsonlExporter(reader=AddedMeanwhile()).export(
            open_dataset(dataset.path), tmp_path / "exported"
        )

        ids = _sorted_ids(open_dataset(dataset.path))
        assert len(ids["bboxes"]) == 2
        assert _sorted_ids(_import_by_its_own_spec(exported, tmp_path / "again")) == ids


REVIEWED = ["accepted"]


def _record_line(exported: Path) -> dict:
    """The review fixture's one record line (line 1 is the header)."""
    lines = (exported / "train" / "metadata.jsonl").read_text(encoding="utf-8").splitlines()
    return json.loads(lines[1])


def _entities(line: dict) -> dict[str, dict]:
    return {entity["id"]: entity for entity in line.get("entities", [])}


def _annotation_ids(line: dict) -> set[str]:
    return {annotation["id"] for entity in line.get("entities", []) for annotation in entity.get("annotations", [])}


class TestExportByReviewStatus:
    """An export keeps the model annotations of the selected review statuses (spec amendment 2026-10-05)."""

    @pytest.fixture()
    def review_dataset(self, tmp_path: Path) -> Dataset:
        return build_review_dataset(tmp_path / "review_ds")

    def test_keeps_annotations_no_model_produced_and_the_selected_ones(self, review_dataset: Dataset, tmp_path: Path):
        line = _record_line(export_dataset(review_dataset, tmp_path / "out", review_statuses=REVIEWED))

        assert _annotation_ids(line) == KEPT_ANNOTATIONS
        assert set(_entities(line)) == KEPT_ENTITIES

    def test_an_emptied_entity_leaves_with_its_states(self, review_dataset: Dataset, tmp_path: Path):
        entities = _entities(_record_line(export_dataset(review_dataset, tmp_path / "out", review_statuses=REVIEWED)))

        assert not DROPPED_ENTITIES & set(entities)
        # e_mixed lost its pending box but kept its accepted mask: it stays, and so does its state.
        assert [annotation["id"] for annotation in entities["e_mixed"]["annotations"]] == ["m_mixed_accepted"]
        assert sum(len(entity.get("states", [])) for entity in entities.values()) == len(KEPT_STATES)
        assert entities["e_mixed"]["states"]

    def test_an_entity_that_never_had_annotations_stays(self, review_dataset: Dataset, tmp_path: Path):
        entities = _entities(_record_line(export_dataset(review_dataset, tmp_path / "out", review_statuses=REVIEWED)))

        assert entities["e_bare"] == {"id": "e_bare", "attrs": {"category": "tree"}}

    def test_a_kept_entity_keeps_its_parents(self, review_dataset: Dataset, tmp_path: Path):
        entities = _entities(_record_line(export_dataset(review_dataset, tmp_path / "out", review_statuses=REVIEWED)))

        # Their only boxes are pending, but e_child is kept and names e_parent, which names e_grandparent.
        assert entities["e_child"]["parent_id"] == "e_parent"
        assert entities["e_parent"]["parent_id"] == "e_grandparent"
        assert "annotations" not in entities["e_parent"]
        assert "annotations" not in entities["e_grandparent"]
        # A dropped child protects nothing.
        assert "e_lone_parent" not in entities

    def test_a_kept_relation_keeps_the_entity_it_points_at(self, review_dataset: Dataset, tmp_path: Path):
        entities = _entities(_record_line(export_dataset(review_dataset, tmp_path / "out", review_statuses=REVIEWED)))

        # r_human points at e_related's pending box, r_model_pending at e_pending's.
        assert "e_related" in entities
        assert "annotations" not in entities["e_related"]
        # No person can review a relation: the model's, although pending, is kept, and protects.
        assert "e_pending" in entities
        assert "annotations" not in entities["e_pending"]

    def test_the_filtered_export_reimports(self, review_dataset: Dataset, tmp_path: Path):
        exported = export_dataset(review_dataset, tmp_path / "out", review_statuses=REVIEWED)

        spec = ImportSpec.from_yaml(exported / "dataset.yaml")
        reimported = open_dataset(
            import_dataset(exported, tmp_path / "data", spec, importer=PixanoJsonlImporter()).dataset_path
        )

        ids = _sorted_ids(reimported)
        assert set(ids["entities"]) == KEPT_ENTITIES
        assert set(ids["bboxes"]) | set(ids["masks"]) == KEPT_ANNOTATIONS
        assert len(ids["entity_dynamic_states"]) == len(KEPT_STATES)
        assert {row.id: row.parent_id for row in reimported.get_data("entities") if row.parent_id} == {
            "e_child": "e_parent",
            "e_parent": "e_grandparent",
        }

    def test_dataset_yaml_records_the_selection_in_declaration_order(self, review_dataset: Dataset, tmp_path: Path):
        exported = export_dataset(
            review_dataset, tmp_path / "out", review_statuses=["accepted", "pending", "accepted"]
        )

        spec = ImportSpec.from_yaml(exported / "dataset.yaml")  # still a valid import spec
        assert spec.options == {"review_statuses": ["pending", "accepted"]}

    def test_dataset_yaml_records_the_selection_beside_the_format_options(
        self, review_dataset: Dataset, tmp_path: Path
    ):
        exported = export_dataset(
            review_dataset,
            tmp_path / "out",
            options={"include_record_fields": ["status"]},
            review_statuses=["accepted"],
        )

        spec = ImportSpec.from_yaml(exported / "dataset.yaml")
        assert spec.options == {"include_record_fields": ["status"], "review_statuses": ["accepted"]}

    def test_a_model_annotation_without_status_counts_as_pending(self, review_dataset: Dataset, tmp_path: Path):
        line = _record_line(export_dataset(review_dataset, tmp_path / "out", review_statuses=["pending"]))

        assert {"b_pending", "b_reimported"} <= _annotation_ids(line)
        assert not {"b_accepted", "m_mixed_accepted"} & _annotation_ids(line)

    def test_the_selection_applies_to_every_annotation_kind(self, review_dataset: Dataset, tmp_path: Path):
        line = _record_line(export_dataset(review_dataset, tmp_path / "out", review_statuses=["pending"]))

        mixed = _entities(line)["e_mixed"]
        assert [annotation["id"] for annotation in mixed["annotations"]] == ["b_mixed_pending"]
        assert "m_mixed_accepted" not in _annotation_ids(line)

    def test_no_selection_exports_every_row(self, review_dataset: Dataset, tmp_path: Path):
        exported = export_dataset(review_dataset, tmp_path / "out")

        line = _record_line(exported)
        assert set(_entities(line)) == KEPT_ENTITIES | DROPPED_ENTITIES
        assert _annotation_ids(line) == KEPT_ANNOTATIONS | DROPPED_ANNOTATIONS
        assert "options" not in yaml.safe_load((exported / "dataset.yaml").read_text(encoding="utf-8"))

    def test_selecting_every_status_writes_the_lines_of_no_selection(self, review_dataset: Dataset, tmp_path: Path):
        unfiltered = export_dataset(review_dataset, tmp_path / "unfiltered")
        everything = export_dataset(review_dataset, tmp_path / "everything", review_statuses=["pending", "accepted"])

        metadata = Path("train") / "metadata.jsonl"
        assert (everything / metadata).read_bytes() == (unfiltered / metadata).read_bytes()

    # A reject deletes the row, and a saved edit accepts it: neither "rejected" nor "corrected" is a status.
    @pytest.mark.parametrize("status", ["bogus", "", "Accepted", "corrected", "rejected"])
    def test_an_unknown_status_is_refused_before_writing(self, review_dataset: Dataset, tmp_path: Path, status: str):
        with pytest.raises(SpecValidationError, match="review_statuses"):
            export_dataset(review_dataset, tmp_path / "out", review_statuses=[status])
        assert not (tmp_path / "out").exists()

    def test_the_selection_is_not_a_format_option(self, review_dataset: Dataset, tmp_path: Path):
        # An exported dataset.yaml records it under `options`; copied back there, it must not pass silently.
        with pytest.raises(SpecValidationError, match="not a format option"):
            export_dataset(review_dataset, tmp_path / "out", options={"review_statuses": REVIEWED})


# A model's output stored as the JSONL importer stores it: the header's default source, and no
# review status, since the grammar carries none.
MODEL_HEADER = {"$pixano": "jsonl/2", "defaults": {"source": {"type": "model", "name": "detector"}}}


def _with_model_header(source: Path) -> Path:
    """A corpus whose rows a model produced: its lines under a header giving every row that source."""
    metadata = source / "train" / "metadata.jsonl"
    metadata.write_text(json.dumps(MODEL_HEADER) + "\n" + metadata.read_text(encoding="utf-8"), encoding="utf-8")
    return source


def _set_statuses(dataset: Dataset, table_name: str, statuses: dict[str, str]) -> None:
    """Store review decisions on a table's rows, by row id."""
    rows = dataset.get_data(table_name, ids=list(statuses))
    for row in rows:
        row.review_status = statuses[row.id]
    dataset.update_data(table_name, rows)


TRACK_SPEC = {
    "dataset": {"name": "tracks", "workspace": "video"},
    "schema": {
        "views": {"camera": {"kind": "sequence_frames"}},
        "entity": {"attrs": {"category": "str"}},
        "annotations": ["bbox", "tracklet"],
    },
    "ids": {"namespace": "tracks"},
}
FRAME_COUNT = 2


def _track_source(source: Path) -> Path:
    """Two objects tracked by a model across two frames: e_bear and e_fox, each with its tracklet."""
    frames = source / "train" / "frames"
    frames.mkdir(parents=True)
    for frame_index in range(FRAME_COUNT):
        shutil.copy(IMAGE_JPG_ASSET_URL, frames / f"{frame_index:05d}.jpg")

    def tracked(name: str) -> dict:
        return {
            "id": f"e_{name}",
            "attrs": {"category": name},
            "tracklets": [{"id": f"t_{name}", "view": "camera", "start_timestep": 0, "end_timestep": FRAME_COUNT - 1}],
            "annotations": [
                {
                    "id": f"b_{name}_{frame_index}",
                    "kind": "bbox",
                    "view": "camera",
                    "frame_index": frame_index,
                    "coords": [0.1, 0.2, 0.3, 0.4],
                    "format": "xywh",
                    "is_normalized": True,
                }
                for frame_index in range(FRAME_COUNT)
            ],
        }

    line = {
        "id": "rec",
        "views": {
            "camera": {
                "frames": [
                    {"uri": f"frames/{frame_index:05d}.jpg", "frame_index": frame_index}
                    for frame_index in range(FRAME_COUNT)
                ],
                "fps": 24,
            }
        },
        "entities": [tracked("bear"), tracked("fox")],
    }
    metadata = source / "train" / "metadata.jsonl"
    metadata.write_text(json.dumps(MODEL_HEADER) + "\n" + json.dumps(line) + "\n", encoding="utf-8")
    return source


class TestExportByReviewStatusKeepsWhatNobodyReviews:
    """The selection filters only the kinds a person can review (`is_reviewable_annotation`)."""

    def test_a_tracklet_stays_with_its_entity(self, tmp_path: Path):
        """A tracklet is the span of an object across frames, which its kept boxes still name. It
        was filtered as a pending model row, and the re-import derived another under a new id."""
        spec = ImportSpec.model_validate(TRACK_SPEC)
        source = _track_source(tmp_path / "src")
        dataset = open_dataset(import_dataset(source, tmp_path / "data", spec).dataset_path)
        assert {(row.id, row.source_type, row.review_status) for row in dataset.get_data("tracklets")} == {
            ("t_bear", "model", ""),
            ("t_fox", "model", ""),
        }
        _set_statuses(
            dataset,
            "bboxes",
            {
                **dict.fromkeys(["b_bear_0", "b_bear_1"], "accepted"),
                **dict.fromkeys(["b_fox_0", "b_fox_1"], "pending"),
            },
        )

        exported = export_dataset(dataset, tmp_path / "out", review_statuses=["accepted"])
        reimported = open_dataset(import_dataset(exported, tmp_path / "again", spec).dataset_path)

        # The fox lost every box, so it goes, and its tracklet with it.
        assert [row.id for row in reimported.get_data("tracklets")] == ["t_bear"]
        assert {row.id: row.tracklet_id for row in reimported.get_data("bboxes")} == {
            "b_bear_0": "t_bear",
            "b_bear_1": "t_bear",
        }

    @pytest.mark.parametrize("source_type", ["other", "ground_truth"])
    def test_a_tracklet_no_model_produced_keeps_its_entity(self, tmp_path: Path, source_type: str):
        """Every annotation no model produced is exported. The legacy interface's tracking makes the
        tracklet as the person's ('other') and every mask as the model's; a plain export and re-import
        stamps the tracklet ground truth. The fox's tracklet went with the fox once its boxes were
        left out."""
        spec = ImportSpec.model_validate(TRACK_SPEC)
        dataset = open_dataset(import_dataset(_track_source(tmp_path / "src"), tmp_path / "data", spec).dataset_path)
        (fox_track,) = dataset.get_data("tracklets", ids=["t_fox"])
        fox_track.source_type = source_type
        dataset.update_data("tracklets", [fox_track])
        _set_statuses(
            dataset,
            "bboxes",
            {
                **dict.fromkeys(["b_bear_0", "b_bear_1"], "accepted"),
                **dict.fromkeys(["b_fox_0", "b_fox_1"], "pending"),
            },
        )

        exported = export_dataset(dataset, tmp_path / "out", review_statuses=["accepted"])
        reimported = open_dataset(import_dataset(exported, tmp_path / "again", spec).dataset_path)

        assert sorted(row.id for row in reimported.get_data("tracklets")) == ["t_bear", "t_fox"]
        assert sorted(row.id for row in reimported.get_data("entities")) == ["e_bear", "e_fox"]
        assert sorted(row.id for row in reimported.get_data("bboxes")) == ["b_bear_0", "b_bear_1"]

    def test_a_text_span_is_kept_whatever_its_status(self, tmp_path: Path):
        """No interface shows a text span for review: nobody could have accepted it."""
        source = _with_model_header(materialize_corpus("mel", tmp_path / "src"))
        dataset = _import(source, tmp_path / "data", "mel")
        (box,) = dataset.get_data("bboxes")
        (span,) = dataset.get_data("text_spans")
        assert (span.source_type, span.review_status) == ("model", "")
        _set_statuses(dataset, "bboxes", {box.id: "accepted"})

        line = _record_line(export_dataset(dataset, tmp_path / "out", review_statuses=["accepted"]))

        assert _annotation_ids(line) == {box.id, span.id}


def _tracked_object_with_a_relation(path: Path, tracklet_source: str) -> Dataset:
    """An object whose only box is pending, with its tracklet and dynamic state, and a person's
    relation from their own box to the object's tracklet."""
    dataset = create_dataset(
        path,
        DatasetInfo(
            name="relation_ds",
            workspace=WorkspaceType.IMAGE,
            record=Record,
            entity=Entity,
            entity_dynamic_state=EntityDynamicState,
            bbox=BBox,
            tracklet=Tracklet,
            relation=Relation,
            views={"image": Image},
        ),
    )

    def box(box_id: str, entity_id: str, source_type: str, review_status: str = "") -> BBox:
        return BBox(
            id=box_id,
            record_id="rec",
            view_id="img",
            entity_id=entity_id,
            coords=[0.1, 0.1, 0.2, 0.2],
            format="xywh",
            is_normalized=True,
            source_type=source_type,
            review_status=review_status,
        )

    dataset.add_records(
        {
            "records": [Record(id="rec", split="train")],
            "images": [Image(id="img", record_id="rec", logical_name="image", uri="img.jpg", width=8, height=8)],
            "entities": [Entity(id="e_obj", record_id="rec"), Entity(id="e_person", record_id="rec")],
            "entity_dynamic_states": [
                EntityDynamicState(id="s_obj", record_id="rec", entity_id="e_obj", view_id="img")
            ],
            "bboxes": [box("b_obj", "e_obj", "model", "pending"), box("b_person", "e_person", "human")],
            "tracklets": [
                Tracklet(
                    id="t_obj",
                    record_id="rec",
                    view_id="img",
                    entity_id="e_obj",
                    start_timestep=0,
                    end_timestep=1,
                    source_type=tracklet_source,
                )
            ],
            "relations": [
                Relation(
                    id="r_follows",
                    record_id="rec",
                    view_id="img",
                    predicate="follows",
                    subject_id="b_person",
                    object_id="t_obj",
                    source_type="human",
                )
            ],
        }
    )
    return dataset


class TestReaderGuarantees:
    def test_review_selection_adds_no_query(self, tmp_path: Path):
        dataset = build_review_dataset(tmp_path / "review_ds")

        unfiltered: list[str] = []
        filtered: list[str] = []
        list(RecordBundleReader(query_counter=unfiltered.append).iter_bundles(dataset))
        list(RecordBundleReader(query_counter=filtered.append, review_statuses=REVIEWED).iter_bundles(dataset))

        assert filtered == unfiltered

    def test_review_selection_keeps_relations_and_drops_states_with_their_entity(self, tmp_path: Path):
        # Neither exporter writes relations; the reader still hands every consumer the same selection.
        dataset = build_review_dataset(tmp_path / "review_ds")

        (bundle,) = RecordBundleReader(review_statuses=REVIEWED).iter_bundles(dataset)

        assert {row.id for row in bundle.components["relations"]} == KEPT_RELATIONS
        assert {row.id for row in bundle.components["entity_dynamic_states"]} == KEPT_STATES

    @pytest.mark.parametrize("source_type", ["model", "human"])
    def test_a_kept_relation_naming_a_tracklet_keeps_its_entity(self, tmp_path: Path, source_type: str):
        """A relation links annotations, a tracklet among them (`utils/integrity.py`): it protects
        the entity of what it names. Naming the object's pending box kept the object, its tracklet
        and its states; naming its tracklet kept none of them."""
        dataset = _tracked_object_with_a_relation(tmp_path / "relation_ds", source_type)

        (bundle,) = RecordBundleReader(review_statuses=REVIEWED).iter_bundles(dataset)

        assert {row.id for row in bundle.components["entities"]} == {"e_obj", "e_person"}
        assert [row.id for row in bundle.components["tracklets"]] == ["t_obj"]
        assert [row.id for row in bundle.components["entity_dynamic_states"]] == ["s_obj"]
        assert [row.id for row in bundle.components["relations"]] == ["r_follows"]
        assert [row.id for row in bundle.components["bboxes"]] == ["b_person"]

    @pytest.mark.parametrize("status", ["bogus", "", "corrected", "rejected"])
    def test_reader_refuses_an_unknown_status(self, status: str):
        with pytest.raises(ValueError):
            RecordBundleReader(review_statuses=[status])

    def test_no_per_record_queries(self, tmp_path: Path):
        source = materialize_corpus("multiview", tmp_path / "src")
        dataset = _import(source, tmp_path / "data", "multiview")

        queries: list[str] = []
        reader = RecordBundleReader(page_size=8, query_counter=queries.append)
        bundles = list(reader.iter_bundles(dataset))

        assert len(bundles) == 1
        # 1 ids scan + 1 record page + at most a few sub-batches per component table —
        # bounded by tables, never by records.
        assert len(queries) <= 2 + 2 * len(dataset.info.tables)

    def test_bytes_in_flight_shrinks_blob_batches(self, tmp_path: Path):
        source = materialize_corpus("multiview", tmp_path / "src")
        dataset = _import(source, tmp_path / "data", "multiview")

        queries: list[str] = []
        # Budget below one image's size: image sub-batches must fall to size 1.
        reader = RecordBundleReader(max_bytes_in_flight=1_000, initial_blob_batch=64, query_counter=queries.append)
        bundles = list(reader.iter_bundles(dataset))
        assert bundles[0].components["images"] and len(bundles[0].components["images"]) == 2

    def test_completeness_on_fixture_dataset(self, dataset_multi_view_tracking_and_image: Dataset):
        reader = RecordBundleReader(page_size=3)
        bundles = list(reader.iter_bundles(dataset_multi_view_tracking_and_image))
        record_count = dataset_multi_view_tracking_and_image.open_table("records").count_rows()
        assert len(bundles) == record_count
        assert sorted({bundle.record_id for bundle in bundles}) == sorted(
            row["id"]
            for row in dataset_multi_view_tracking_and_image.open_table("records")
            .search()
            .select(["id"])
            .limit(None)
            .to_list()
        )
        total_components = sum(len(rows) for bundle in bundles for rows in bundle.components.values())
        expected_components = sum(
            dataset_multi_view_tracking_and_image.open_table(name).count_rows()
            for name in dataset_multi_view_tracking_and_image.info.tables
            if name not in ("records", "embeddings")
        )
        assert total_components >= expected_components - _embedding_rows(dataset_multi_view_tracking_and_image)


def _embedding_rows(dataset: Dataset) -> int:
    total = 0
    for name in dataset.info.tables:
        if "embedding" in name:
            total += dataset.open_table(name).count_rows()
    return total


def _video_track_source(tmp_path: Path, **camera: object) -> Path:
    """The video_track corpus, its camera view given these extra fields."""
    source = materialize_corpus("video_track", tmp_path)
    metadata = source / "train" / "metadata.jsonl"
    header, line = metadata.read_text(encoding="utf-8").splitlines()
    record = json.loads(line)
    record["views"]["camera"].update(camera)
    metadata.write_text(f"{header}\n{json.dumps(record)}\n", encoding="utf-8")
    return source


def _stored_video(dataset: Dataset) -> dict:
    """The one video row as the table stores it, read past the `Video` validator."""
    [row] = dataset.open_table("videos").search().select(["to_timestamp", "duration"]).to_list()
    return row


@pytest.mark.skipif(not ffprobe_available(), reason="ffprobe not installed")
class TestVideoWindowEnds:
    """A video's end is imported and exported as a time, never as the -1 end-of-media marker (DATA-13)."""

    @pytest.mark.parametrize("camera", [{}, {"to_timestamp": -1.0}], ids=["open", "legacy-marker"])
    def test_an_open_window_ends_with_the_media(self, camera: dict, tmp_path: Path):
        dataset = _import(_video_track_source(tmp_path / "src", **camera), tmp_path / "data", "video_track")

        stored = _stored_video(dataset)
        assert stored["to_timestamp"] > 0
        assert stored["to_timestamp"] == pytest.approx(stored["duration"])
        view = _record_line(export_dataset(dataset, tmp_path / "out", media="files"))["views"]["camera"]
        assert view["to_timestamp"] == pytest.approx(stored["to_timestamp"])

    def test_an_unprobed_window_has_no_end_and_exports_none(self, tmp_path: Path):
        source = _video_track_source(tmp_path / "src")
        media = {"mode": "uri", "uri_prefix": "https://cdn.example.com/video_track/"}
        dataset = _import(source, tmp_path / "data", "video_track", {"media": media})

        assert _stored_video(dataset)["to_timestamp"] is None
        exported = export_dataset(dataset, tmp_path / "out", media="uris")
        assert "to_timestamp" not in _record_line(exported)["views"]["camera"]
        assert "-1" not in (exported / "train" / "metadata.jsonl").read_text(encoding="utf-8")


# A served image: the export writes it as it is (media "uris"), and the import takes it back.
SERVED_IMAGE_URI = "https://cdn.example.com/outside_shorthand/img.jpg"
OUTSIDE_SHORTHAND_NAMESPACE = "outside_shorthand"


class VectorEntity(Entity):
    """An entity with a fixed-size vector, a field type the schema shorthand cannot declare."""

    embedding: Vector(2) = [0.0, 0.0]  # type: ignore[valid-type]


class NullableEntity(Entity):
    """An entity with a field that may be null, which the schema shorthand has no key for."""

    note: str | None = None


class NullableBBox(BBox):
    """A box with an attribute that may be null."""

    reviewer: str | None = None


class ReviewedEntityState(EntityDynamicState):
    """Per-frame states of an entity with a field of their own. No state is written, so the field keeps the
    slot declared once an export drops the kinds that hold no row and have no field of their own (API-94,
    target)."""

    reviewed: bool = False


# Each schema the shorthand cannot write, with the attrs its entity and its box carry in the source.
OUTSIDE_SHORTHAND_CASES = pytest.mark.parametrize(
    ("entity", "bbox", "states", "entity_attrs", "box_attrs"),
    [
        (VectorEntity, BBox, ReviewedEntityState, {"embedding": [0.5, 0.25]}, {}),
        (VectorEntity, BBox, None, {"embedding": [0.5, 0.25]}, {}),
        (NullableEntity, BBox, ReviewedEntityState, {"note": None}, {}),
        (Entity, NullableBBox, ReviewedEntityState, {}, {"reviewer": None}),
    ],
    ids=["fixed-size-vector", "without-entity-states", "nullable-entity-field", "nullable-annotation-field"],
)


def _source_outside_the_shorthand(
    path: Path,
    entity: type[Entity],
    bbox: type[BBox],
    states: type[EntityDynamicState] | None,
    entity_attrs: dict,
    box_attrs: dict,
    views: tuple[str, ...] = ("image",),
) -> Path:
    """A JSONL source of one record, whose dataset.yaml declares with `schema_manifest` a schema the
    shorthand cannot write: an entity, its per-frame states when `states` is given, its box on the
    first of `views`, and those image views in the order given."""
    manifest = {
        "record": _serialize_table_schema(Record),
        "entity": _serialize_table_schema(entity),
        "bbox": _serialize_table_schema(bbox),
        "views": {name: _serialize_table_schema(Image) for name in views},
    }
    if states is not None:
        manifest["entity_dynamic_state"] = _serialize_table_schema(states)
    spec = {
        "pixano": 2,
        "dataset": {"name": OUTSIDE_SHORTHAND_NAMESPACE, "workspace": "image"},
        "format": "pixano_jsonl",
        "media": {"mode": "uri"},
        "schema_manifest": manifest,
    }
    box = {
        "kind": "bbox",
        "id": "box",
        "view": views[0],
        "coords": [0.1, 0.1, 0.2, 0.2],
        "format": "xywh",
        "is_normalized": True,
    }
    if box_attrs:
        box["attrs"] = box_attrs
    line = {
        "id": "rec",
        "views": {name: {"uri": SERVED_IMAGE_URI, "width": 8, "height": 8} for name in views},
        "entities": [{"id": "ent", "attrs": entity_attrs, "annotations": [box]}],
    }
    (path / "train").mkdir(parents=True)
    (path / "dataset.yaml").write_text(yaml.safe_dump(spec, sort_keys=False), encoding="utf-8")
    (path / "train" / "metadata.jsonl").write_text(json.dumps(line) + "\n", encoding="utf-8")
    return path


def _declared_slots(source: Path) -> set[str]:
    """The slots a source's `schema_manifest` declares, its views aside."""
    manifest = yaml.safe_load((source / "dataset.yaml").read_text(encoding="utf-8"))["schema_manifest"]
    return set(manifest) - {"views"}


def _import_with_spec_of(source: Path, data_dir: Path) -> Dataset:
    """Import a source with the dataset.yaml it holds, under the namespace of both imports (IO-35)."""
    spec = ImportSpec.from_yaml(source / "dataset.yaml").model_copy(
        update={"ids": IdPolicy(namespace=OUTSIDE_SHORTHAND_NAMESPACE)}
    )
    result = import_dataset(source, data_dir, spec, importer=PixanoJsonlImporter())
    return open_dataset(result.dataset_path)


class TestExportedSchemaManifest:
    """A schema the shorthand cannot write exports as a `schema_manifest` of every slot (IO-138)."""

    @OUTSIDE_SHORTHAND_CASES
    def test_the_manifest_holds_every_slot_as_info_json_stores_it(
        self,
        entity: type[Entity],
        bbox: type[BBox],
        states: type[EntityDynamicState] | None,
        entity_attrs: dict,
        box_attrs: dict,
        tmp_path: Path,
    ):
        source = _source_outside_the_shorthand(tmp_path / "src", entity, bbox, states, entity_attrs, box_attrs)
        dataset = _import_with_spec_of(source, tmp_path / "data1")

        exported = export_dataset(dataset, tmp_path / "exported", media="uris")

        written = yaml.safe_load((exported / "dataset.yaml").read_text(encoding="utf-8"))
        assert "schema" not in written
        manifest = written["schema_manifest"]
        # The source declares only these slots, so the export declares exactly them.
        slots = _declared_slots(source)
        assert set(manifest) == slots | {"views"}
        for slot in slots:
            assert manifest[slot] == _serialize_table_schema(getattr(dataset.info, slot))

    @OUTSIDE_SHORTHAND_CASES
    def test_the_export_imports_again_with_its_own_dataset_yaml(
        self,
        entity: type[Entity],
        bbox: type[BBox],
        states: type[EntityDynamicState] | None,
        entity_attrs: dict,
        box_attrs: dict,
        tmp_path: Path,
    ):
        source = _source_outside_the_shorthand(tmp_path / "src", entity, bbox, states, entity_attrs, box_attrs)
        first = _import_with_spec_of(source, tmp_path / "data1")

        second = _import_with_spec_of(export_dataset(first, tmp_path / "exported", media="uris"), tmp_path / "data2")

        assert _sorted_ids(second) == _sorted_ids(first)
        for slot in _declared_slots(source):
            assert _serialize_table_schema(getattr(second.info, slot)) == _serialize_table_schema(
                getattr(first.info, slot)
            )
        (reimported_entity,) = second.get_data("entities")
        (reimported_box,) = second.get_data("bboxes")
        assert _attrs_of(reimported_entity, entity_attrs) == entity_attrs
        assert _attrs_of(reimported_box, box_attrs) == box_attrs

    def test_the_manifest_keeps_the_views_in_the_order_info_json_stores_them(self, tmp_path: Path):
        views = ("rgb", "depth")
        source = _source_outside_the_shorthand(
            tmp_path / "src", VectorEntity, BBox, None, {"embedding": [0.5, 0.25]}, {}, views
        )
        first = _import_with_spec_of(source, tmp_path / "data1")
        assert tuple(first.info.views) == views

        exported = export_dataset(first, tmp_path / "exported", media="uris")

        manifest = yaml.safe_load((exported / "dataset.yaml").read_text(encoding="utf-8"))["schema_manifest"]
        assert tuple(manifest["views"]) == views
        second = _import_with_spec_of(exported, tmp_path / "data2")
        assert tuple(second.info.views) == views

    def test_a_schema_the_shorthand_writes_still_exports_as_the_shorthand(self, tmp_path: Path):
        source = _source_outside_the_shorthand(tmp_path / "src", Entity, BBox, ReviewedEntityState, {}, {})
        dataset = _import_with_spec_of(source, tmp_path / "data1")

        exported = export_dataset(dataset, tmp_path / "exported", media="uris")

        written = yaml.safe_load((exported / "dataset.yaml").read_text(encoding="utf-8"))
        assert "schema_manifest" not in written
        assert written["schema"]["annotations"] == ["bbox"]


def _attrs_of(row: Any, expected: dict) -> dict:
    """The values a row holds for the attrs a test expects, a fixed-size vector read as a list."""
    return {
        name: list(value) if isinstance(value, FixedSizeListMixin) else value
        for name, value in ((name, getattr(row, name)) for name in expected)
    }
