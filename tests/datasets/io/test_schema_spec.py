# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

from pathlib import Path

import pytest
from pydantic import ValidationError, create_model

from pixano.datasets import DatasetInfo
from pixano.datasets.dataset_schema import _deserialize_table_schema, _serialize_table_schema
from pixano.datasets.io import ImportSpec, SchemaSpec, SpecValidationError, resolve_dataset_info, workspace_preset
from pixano.datasets.io.testing import create_dataset
from pixano.datasets.workspaces import WorkspaceType
from pixano.schemas import BBox, Entity, Image, Record


def _schemas_field_identical(left: type | None, right: type | None) -> bool:
    """Field-level identity: same manifest (base + custom fields), class name aside."""
    if left is None or right is None:
        return left is right
    left_manifest = _serialize_table_schema(left)
    right_manifest = _serialize_table_schema(right)
    return (left_manifest["base"], left_manifest["fields"]) == (right_manifest["base"], right_manifest["fields"])


def _infos_field_identical(left: DatasetInfo, right: DatasetInfo) -> bool:
    if set(left.tables) != set(right.tables):
        return False
    return all(_schemas_field_identical(left.tables[name], right.tables[name]) for name in left.tables)


class TestSchemaSpecCompile:
    def test_spec_example_block_compiles(self):
        schema = SchemaSpec.model_validate(
            {
                "views": {"rgb": {"kind": "image"}, "thermal": {"kind": "image"}},
                "record": {"attrs": {"license": "str"}},
                "entity": {"attrs": {"category": "str", "is_difficult": {"type": "bool", "default": False}}},
                "annotations": ["bbox", "multi_path"],
            }
        )
        info = schema.compile(WorkspaceType.IMAGE)

        assert set(info.views) == {"rgb", "thermal"}
        assert info.views["rgb"] is info.views["thermal"]  # one class per kind (shared table)
        assert "license" in info.record.model_fields
        assert info.record.model_fields["license"].default == ""
        assert info.entity.model_fields["is_difficult"].default is False
        assert set(info.tables) == {"records", "images", "entities", "bboxes", "multi_paths"}
        assert info.keypoint is None  # the annotations list replaced the preset's slots

    def test_compiled_info_round_trips_through_the_catalogue(self, tmp_path: Path):
        schema = SchemaSpec.model_validate({"entity": {"attrs": {"category": "str"}}, "annotations": ["bbox"]})
        info = schema.compile(WorkspaceType.IMAGE)
        info.name = "compiled"

        loaded = create_dataset(tmp_path / "ds", info).info

        assert "category" in loaded.entity.model_fields
        assert all(_schemas_field_identical(info.tables[name], loaded.tables[name]) for name in info.tables)

    def test_unknown_view_kind_and_slot(self):
        """IO-115: refused when the spec is validated, before the schema is compiled or any job starts."""
        with pytest.raises(ValidationError, match=r"views\n.*unknown kind 'hologram' in 'x'"):
            SchemaSpec.model_validate({"views": {"x": {"kind": "hologram"}}})
        with pytest.raises(ValidationError, match=r"views\n.*unknown kind 'hologram' in 'x'"):
            SchemaSpec.model_validate({"views": {"x": "hologram"}})
        with pytest.raises(ValidationError, match=r"views\n.*unknown kind \['image'\] in 'x'"):
            SchemaSpec.model_validate({"views": {"x": {"kind": ["image"]}}})
        with pytest.raises(ValidationError, match=r"annotations\n.*unknown slot\(s\) \['hologram_box'\]"):
            SchemaSpec.model_validate({"annotations": ["hologram_box"]})
        with pytest.raises(ValidationError, match=r"annotations\n.*unknown slot\(s\) \['hologram_box'\]"):
            SchemaSpec.model_validate({"annotations": {"hologram_box": {}}})

    def test_a_view_without_a_kind_is_left_to_the_format(self):
        """LeRobot gives a camera its kind: a view that declares attrs alone is a valid spec."""
        schema = SchemaSpec.model_validate({"views": {"top": {"attrs": {"quality": "float"}}}})

        with pytest.raises(SpecValidationError, match="unknown kind None"):
            schema.compile(WorkspaceType.IMAGE)

    def test_dict_typed_attr_is_out_of_dialect(self):
        with pytest.raises(ValidationError, match="custom Python importer"):
            SchemaSpec.model_validate({"entity": {"attrs": {"meta": {"type": "dict"}}}})

    def test_conflicting_attrs_on_shared_kind(self):
        schema = SchemaSpec.model_validate(
            {
                "views": {
                    "a": {"kind": "image", "attrs": {"exposure": "float"}},
                    "b": {"kind": "image", "attrs": {"gain": "float"}},
                }
            }
        )
        with pytest.raises(SpecValidationError, match="identical attrs"):
            schema.compile(WorkspaceType.IMAGE)

    def test_mel_entity_attrs_extend_the_preset_entity(self):
        """Entity attrs land on the workspace preset's entity class, not bare Entity (MEL keeps `name`)."""
        schema = SchemaSpec.model_validate({"entity": {"attrs": {"category": "str"}}})
        info = schema.compile(WorkspaceType.IMAGE_TEXT_ENTITY_LINKING)
        assert "name" in info.entity.model_fields
        assert "category" in info.entity.model_fields

    def test_collection_default_must_be_list(self):
        with pytest.raises(ValidationError, match="collection default must be a list"):
            SchemaSpec.model_validate(
                {"entity": {"attrs": {"tags": {"type": "str", "collection": True, "default": "foo"}}}}
            )

    def test_collection_list_default_compiles(self):
        info = SchemaSpec.model_validate(
            {"entity": {"attrs": {"tags": {"type": "str", "collection": True, "default": ["a"]}}}}
        ).compile(WorkspaceType.IMAGE)
        assert info.entity.model_fields["tags"].default == ["a"]

    def test_vqa_annotations_list_controls_message_slot(self):
        """A non-empty annotations list replaces the preset's slots — callers must re-list `message` to keep it."""
        keeps = SchemaSpec.model_validate({"annotations": ["message"]}).compile(WorkspaceType.IMAGE_VQA)
        assert keeps.message is not None
        drops = SchemaSpec.model_validate({"annotations": ["bbox"]}).compile(WorkspaceType.IMAGE_VQA)
        assert drops.message is None


class TestKeysInsideTheSchema:
    """IO-133: a mapping inside `schema` takes `kind` and `attrs`, and refuses any other key."""

    @pytest.mark.parametrize(
        "schema, where",
        [
            ({"views": {"cam": {"kind": "image", "atrs": {"exposure": "float"}}}}, r"views\n.*\['atrs'\] in 'cam'"),
            ({"record": {"atrs": {"license": "str"}}}, r"record\n.*\['atrs'\]"),
            ({"entity": {"attrs": {"category": "str"}, "default": "car"}}, r"entity\n.*\['default'\]"),
            ({"entity_dynamic_state": {"atrs": {"occluded": "bool"}}}, r"entity_dynamic_state\n.*\['atrs'\]"),
            ({"annotations": {"bbox": {"atrs": {"score": "float"}}}}, r"annotations\n.*\['atrs'\] in 'bbox'"),
        ],
    )
    def test_a_misspelled_key_is_refused_where_it_is(self, schema: dict, where: str):
        with pytest.raises(ValidationError, match=where):
            SchemaSpec.model_validate(schema)

    def test_the_import_spec_refuses_it_too(self):
        with pytest.raises(ValidationError, match=r"unknown key\(s\) \['atrs'\] in 'cam'"):
            ImportSpec.model_validate({"schema": {"views": {"cam": {"kind": "image", "atrs": {}}}}})

    def test_kind_and_attrs_are_taken(self):
        schema = SchemaSpec.model_validate(
            {
                "views": {"cam": {"kind": "image", "attrs": {"exposure": "float"}}, "depth": "image"},
                "record": {"attrs": {"license": "str"}},
                "entity": {"attrs": {"category": "str"}},
                "entity_dynamic_state": {"attrs": {"occluded": "bool"}},
                "annotations": {"bbox": {"attrs": {"score": "float"}}, "mask": None},
            }
        )

        info = schema.compile(WorkspaceType.VIDEO)

        assert "exposure" in info.views["cam"].model_fields
        assert "score" in info.bbox.model_fields


class TestAttrsInsideTheSchema:
    """IO-115: the attrs the schema compiler would refuse are refused when the spec is validated."""

    @pytest.mark.parametrize(
        "schema, where",
        [
            ({"record": {"attrs": {"x": "flaot"}}}, r"record\n.*Attr 'x': type 'flaot' is not declarable"),
            ({"entity": {"attrs": "category"}}, r"entity\n.*attrs must be a mapping"),
            ({"entity": {"attrs": ["category"]}}, r"entity\n.*attrs must be a mapping"),
            ({"entity": {"attrs": {"category": 42}}}, r"entity\n.*Attr 'category': a declaration is a type name"),
            ({"entity_dynamic_state": {"attrs": {"seen": "boolean"}}}, r"entity_dynamic_state\n.*Attr 'seen'"),
            ({"views": {"cam": {"kind": "image", "attrs": [1]}}}, r"views\n.*attrs in 'cam' must be a mapping"),
            ({"views": {"top": {"attrs": {"q": "flaot"}}}}, r"views\n.*Attr 'q' in 'top': type 'flaot'"),
            ({"annotations": {"bbox": {"attrs": {"s": "flt"}}}}, r"annotations\n.*Attr 's' in 'bbox': type 'flt'"),
        ],
    )
    def test_an_invalid_attr_is_refused_where_it_is(self, schema: dict, where: str):
        with pytest.raises(ValidationError, match=where):
            SchemaSpec.model_validate(schema)

    def test_empty_attrs_declare_nothing(self):
        """As for the schema compiler: `attrs:` left empty in a dataset.yaml is no error."""
        schema = SchemaSpec.model_validate(
            {"entity": {"attrs": None}, "views": {"cam": {"kind": "image", "attrs": {}}}}
        )

        info = schema.compile(WorkspaceType.IMAGE)

        assert set(info.views) == {"cam"}


class TestFromDatasetInfoInverse:
    @pytest.mark.parametrize(
        "workspace",
        [
            WorkspaceType.IMAGE,
            WorkspaceType.VIDEO,
            WorkspaceType.IMAGE_VQA,
            WorkspaceType.IMAGE_TEXT_ENTITY_LINKING,
        ],
    )
    def test_identity_on_workspace_presets(self, workspace):
        info = workspace_preset(workspace)
        recompiled = SchemaSpec.from_dataset_info(info).compile(workspace)
        assert _infos_field_identical(info, recompiled)

    def test_identity_with_custom_attrs(self):
        original = SchemaSpec.model_validate(
            {
                "views": {"image": {"kind": "image"}},
                "record": {"attrs": {"license": "str"}},
                "entity": {"attrs": {"category": "str", "score": {"type": "float", "required": True}}},
                "annotations": {"bbox": {"attrs": {"quality": "float"}}},
            }
        ).compile(WorkspaceType.IMAGE)

        recompiled = SchemaSpec.from_dataset_info(original).compile(WorkspaceType.IMAGE)
        assert _infos_field_identical(original, recompiled)

    def test_a_shorthand_an_import_would_refuse_is_outside_the_dialect(self):
        # A collection whose default is None is a valid Python schema, but a spec declaring it is
        # refused (IO-115): the exporter needs a SpecValidationError to fall back to schema_manifest.
        record = create_model("TaggedRecord", __base__=Record, tags=(list[str] | None, None))
        info = DatasetInfo(workspace=WorkspaceType.IMAGE, record=record, entity=Entity, views={"image": Image})

        with pytest.raises(SpecValidationError, match="record: Attr 'tags': a collection default must be a list"):
            SchemaSpec.from_dataset_info(info)


class TestSchemaManifestPassthrough:
    def test_exotic_info_round_trips_verbatim(self):
        # A schema outside the authoring dialect (subclass with a custom name) passes
        # through schema_manifest untouched.
        original = DatasetInfo(
            workspace=WorkspaceType.IMAGE,
            record=Record,
            entity=type("ExoticEntity", (Entity,), {"__annotations__": {"wingspan": float}, "wingspan": 0.0}),
            bbox=BBox,
            views={"image": Image},
        )
        manifest = {
            "record": _serialize_table_schema(original.record),
            "entity": _serialize_table_schema(original.entity),
            "bbox": _serialize_table_schema(original.bbox),
            "views": {"image": _serialize_table_schema(Image)},
        }
        spec = ImportSpec.model_validate({"dataset": {"workspace": "image"}, "schema_manifest": manifest})
        resolved = resolve_dataset_info(spec)

        assert _infos_field_identical(original, resolved)
        assert resolved.entity.__name__ == "ExoticEntity"  # verbatim, name preserved

    def test_shorthand_beats_preset_and_manifest_beats_shorthand(self):
        spec = ImportSpec.model_validate({"dataset": {"workspace": "image"}, "schema": {"annotations": ["mask"]}})
        assert set(resolve_dataset_info(spec).tables) == {"records", "images", "entities", "masks"}

        preset_only = ImportSpec.model_validate({"dataset": {"workspace": "image"}})
        assert "keypoints" in resolve_dataset_info(preset_only).tables


class TestSerializerHardError:
    def test_nameless_fields_manifest_raises(self):
        with pytest.raises(ValueError, match="refusing to silently drop"):
            _deserialize_table_schema(
                {"base": "Entity", "fields": {"category": {"type": "str", "collection": False, "required": False}}}
            )

    def test_nameless_empty_fields_still_returns_base(self):
        assert _deserialize_table_schema({"base": "Entity", "fields": {}}) is Entity


class TestSpecExampleYamlStillValid:
    def test_full_yaml_with_schema_compiles(self, tmp_path: Path):
        spec_file = tmp_path / "dataset.yaml"
        spec_file.write_text(
            """
pixano: 2
dataset:
  name: "FLIR ADAS"
  workspace: image
format: pixano_jsonl
schema:
  views:
    rgb: {kind: image}
    thermal: {kind: image}
  entity:
    attrs: {category: str}
  annotations: [bbox]
"""
        )
        spec = ImportSpec.from_yaml(spec_file)
        info = resolve_dataset_info(spec)
        assert set(info.views) == {"rgb", "thermal"}
        assert "category" in info.entity.model_fields
