# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================


import pytest

from pixano.datasets.dataset_info import BOOKMARK_TYPES, LAYOUT_VERSION, DatasetInfo
from pixano.datasets.workspaces import WorkspaceType
from pixano.schemas import BBox, Entity, Image, Record


FIXED_CREATION_DATE = "2025-01-01T00:00:00+00:00"


class TestDatasetInfo:
    def test_init(self):
        info = DatasetInfo(creation_date=FIXED_CREATION_DATE)
        assert info == DatasetInfo(
            id="",
            name="",
            description="",
            size="Unknown",
            creation_date=FIXED_CREATION_DATE,
            workspace=WorkspaceType.UNDEFINED,
        )

        info = DatasetInfo(
            id="id",
            name="pascal",
            description="PASCAL VOC 2007",
            size="8GB",
            workspace=WorkspaceType.IMAGE,
        )

        assert set(type(info).model_fields.keys()) == {
            "id",
            "name",
            "description",
            "size",
            "creation_date",
            "workspace",
            "storage_mode",
            "spec_version",
            "record",
            "entity",
            "entity_dynamic_state",
            "bbox",
            "bbox3d",
            "mask",
            "multi_path",
            "keypoint",
            "classification",
            "relation",
            "tracklet",
            "message",
            "timeseries",
            "text_span",
            "record_statistics",
            "entity_statistics",
            "statistics",
            "views",
            "pixel_values",
            "tables",
        }

        with pytest.raises(ValueError, match="id must not contain spaces"):
            DatasetInfo(
                id="id with space",
                name="pascal",
                description="PASCAL VOC 2007",
                size="8GB",
                workspace=WorkspaceType.IMAGE,
            )

    def test_rejects_tables_mapping(self):
        with pytest.raises(ValueError, match="no longer accepts a 'tables' mapping"):
            DatasetInfo(tables={"records": Record})

    def test_creation_date_auto_populated(self):
        info = DatasetInfo(id="test", name="test")
        assert info.creation_date != ""
        from datetime import datetime

        datetime.fromisoformat(info.creation_date)

    def test_creation_date_preserved_when_set(self):
        info = DatasetInfo(id="test", name="test", creation_date="2025-01-15T10:00:00+00:00")
        assert info.creation_date == "2025-01-15T10:00:00+00:00"

    def test_bookmarks_constant(self):
        assert BOOKMARK_TYPES == ("TODO", "NEW", "FAVORITE")


def test_a_new_one_is_at_the_layout_of_this_release():
    """Version 7: the pixel values of the views, in the rows of the catalogue (DATA-51, DATA-62)."""
    assert DatasetInfo().spec_version == LAYOUT_VERSION == 7
