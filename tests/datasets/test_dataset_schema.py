# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

from pydantic import create_model

from pixano.datasets.dataset_schema import _deserialize_table_schema, _serialize_table_schema, serialize_all_fields
from pixano.schemas import Record, Video


class TestNullableFields:
    """A field that holds null (`X | None`) round-trips through the schema manifest."""

    def test_a_nullable_base_field_serializes(self):
        fields = serialize_all_fields(Video)
        assert fields["to_timestamp"] == {
            "collection": False,
            "type": "float",
            "nullable": True,
            "required": False,
            "default": None,
        }
        assert "nullable" not in fields["from_timestamp"]

    def test_a_base_schema_manifest_stays_as_it_was(self):
        assert _serialize_table_schema(Video) == {"base": "Video", "fields": {}}

    def test_a_nullable_custom_field_round_trips(self):
        schema = create_model("Scored", __base__=Record, score=(float | None, None), tags=(list[str] | None, None))
        manifest = _serialize_table_schema(schema)
        assert manifest["fields"]["score"]["nullable"] is True

        restored = _deserialize_table_schema(manifest)
        assert restored.model_fields["score"].annotation == float | None
        assert restored.model_fields["score"].default is None
        assert restored.model_fields["tags"].annotation == list[str] | None
        assert _serialize_table_schema(restored) == manifest
        assert restored.to_arrow_schema().field("score").nullable
