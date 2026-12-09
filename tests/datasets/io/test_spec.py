# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

from pathlib import Path

import pytest
from pydantic import ValidationError

from pixano.datasets.io import ExportSpec, ImportSpec, SpecValidationError, workspace_preset
from pixano.datasets.io.spec import MelEntity, read_spec_file
from pixano.datasets.workspaces import WorkspaceType


EXAMPLE_YAML = """
pixano: 2
dataset:
  name: "FLIR ADAS"
  description: "RGB + thermal detection"
  workspace: image
format: pixano_jsonl
media:
  mode: embed
schema:
  views:
    rgb: {kind: image}
    thermal: {kind: image}
  record:
    attrs: {license: str}
  entity:
    attrs: {category: str}
  annotations: [bbox, multi_path]
defaults:
  source: {type: ground_truth, name: flir_adas_v2}
ids:
  policy: derive
  namespace: flir_adas_v2
mode: create
options: {}
"""


class TestImportSpec:
    def test_yaml_equals_kwargs(self, tmp_path: Path):
        spec_file = tmp_path / "dataset.yaml"
        spec_file.write_text(EXAMPLE_YAML)
        from_yaml = ImportSpec.from_yaml(spec_file)

        from_kwargs = ImportSpec.model_validate(
            {
                "dataset": {"name": "FLIR ADAS", "description": "RGB + thermal detection", "workspace": "image"},
                "format": "pixano_jsonl",
                "media": {"mode": "embed"},
                "schema": {
                    "views": {"rgb": {"kind": "image"}, "thermal": {"kind": "image"}},
                    "record": {"attrs": {"license": "str"}},
                    "entity": {"attrs": {"category": "str"}},
                    "annotations": ["bbox", "multi_path"],
                },
                "defaults": {"source": {"type": "ground_truth", "name": "flir_adas_v2"}},
                "ids": {"policy": "derive", "namespace": "flir_adas_v2"},
                "mode": "create",
            }
        )
        assert from_yaml == from_kwargs
        assert from_yaml.fingerprint() == from_kwargs.fingerprint()

    def test_defaults(self):
        spec = ImportSpec()
        assert spec.media.mode == "embed"  # embed is the product default (spec §6)
        assert spec.ids.policy == "derive"
        assert spec.mode == "create"
        assert spec.format == "auto"

    def test_unknown_keys_rejected(self, tmp_path: Path):
        spec_file = tmp_path / "dataset.yaml"
        spec_file.write_text("pixano: 2\nmedia_root: /somewhere\n")
        with pytest.raises(SpecValidationError, match="media_root"):
            ImportSpec.from_yaml(spec_file)

    def test_invalid_yaml_carries_file_provenance(self, tmp_path: Path):
        spec_file = tmp_path / "dataset.yaml"
        spec_file.write_text("pixano: [unclosed")
        with pytest.raises(SpecValidationError, match=str(spec_file)):
            ImportSpec.from_yaml(spec_file)

    def test_a_refused_spec_names_each_key_at_fault(self):
        """IO-115: the error names the keys at fault, each with why."""
        with pytest.raises(SpecValidationError) as refused:
            ImportSpec.from_payload({"medai": {}, "media": {"mode": "copy"}, "dataset": {"name": "ok"}})

        message = str(refused.value)
        assert "medai: Extra inputs are not permitted" in message
        assert "media.mode: Input should be 'embed' or 'uri'" in message
        assert "dataset" not in message

    def test_a_spec_that_is_no_mapping_is_refused(self):
        with pytest.raises(SpecValidationError, match="must be a mapping"):
            ImportSpec.from_payload(["format", "coco"])

    def test_invalid_yaml_says_where_without_quoting_the_file(self, tmp_path: Path):
        spec_file = tmp_path / "dataset.yaml"
        spec_file.write_text("pixano: [unclosed\nsecond_line: abc\n")

        with pytest.raises(SpecValidationError) as refused:
            read_spec_file(spec_file)

        message = str(refused.value)
        assert "Invalid YAML at line 2, column 12: expected ',' or ']'" in message
        assert "second_line" not in message

    def test_a_dataset_yaml_that_is_not_utf8_is_refused(self, tmp_path: Path):
        """IO-115: a file that is no text is an invalid spec, not an error the caller cannot map."""
        spec_file = tmp_path / "dataset.yaml"
        spec_file.write_bytes(b"\xff\xfe pixano: 2\n")

        with pytest.raises(SpecValidationError, match="not UTF-8 text"):
            read_spec_file(spec_file)

    def test_an_empty_dataset_yaml_reads_as_nothing(self, tmp_path: Path):
        spec_file = tmp_path / "dataset.yaml"
        spec_file.write_text("")

        assert read_spec_file(spec_file) is None
        with pytest.raises(SpecValidationError, match="YAML mapping"):
            ImportSpec.from_yaml(spec_file)

    def test_fingerprint_changes_with_content(self):
        base = ImportSpec()
        other = ImportSpec.model_validate({"mode": "add"})
        assert base.fingerprint() != other.fingerprint()


class TestExportSpec:
    def test_no_review_selection_by_default(self):
        assert ExportSpec(format="pixano_jsonl", destination="out").review_statuses == []

    def test_review_selection_reads_in_declaration_order_without_repeats(self):
        spec = ExportSpec.model_validate(
            {"format": "coco", "destination": "out", "review_statuses": ["accepted", "pending", "accepted"]}
        )

        assert spec.model_dump(mode="json")["review_statuses"] == ["pending", "accepted"]

    @pytest.mark.parametrize("status", ["bogus", "", "Accepted", "corrected", "rejected"])
    def test_review_selection_takes_review_statuses_only(self, status: str):
        with pytest.raises(ValidationError):
            ExportSpec.model_validate({"format": "coco", "destination": "out", "review_statuses": [status]})

    def test_review_selection_is_not_a_format_option(self):
        with pytest.raises(ValidationError, match="not a format option"):
            ExportSpec.model_validate(
                {"format": "coco", "destination": "out", "options": {"review_statuses": ["accepted"]}}
            )


class TestWorkspacePresets:
    @pytest.mark.parametrize(
        "workspace,expected_tables",
        [
            (WorkspaceType.IMAGE, {"records", "images", "entities", "bboxes", "keypoints"}),
            (
                WorkspaceType.VIDEO,
                {
                    "records",
                    "sequence_frames",
                    "entities",
                    "entity_dynamic_states",
                    "bboxes",
                    "keypoints",
                    "tracklets",
                },
            ),
            (WorkspaceType.IMAGE_VQA, {"records", "images", "entities", "messages"}),
            (
                WorkspaceType.IMAGE_TEXT_ENTITY_LINKING,
                {"records", "images", "texts", "entities", "text_spans", "bboxes", "masks"},
            ),
        ],
    )
    def test_presets_match_v1_builder_defaults(self, workspace, expected_tables):
        info = workspace_preset(workspace)
        assert set(info.tables) == expected_tables
        assert info.workspace == workspace

    def test_presets_are_fresh_instances(self):
        first = workspace_preset(WorkspaceType.IMAGE)
        second = workspace_preset(WorkspaceType.IMAGE)
        assert first is not second

    def test_mel_entity_has_name_field(self):
        info = workspace_preset(WorkspaceType.IMAGE_TEXT_ENTITY_LINKING)
        assert info.entity is MelEntity
        assert "name" in MelEntity.model_fields

    def test_undefined_workspace_has_no_preset(self):
        with pytest.raises(SpecValidationError, match="No workspace preset"):
            workspace_preset(WorkspaceType.UNDEFINED)
