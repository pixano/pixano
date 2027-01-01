# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

import tempfile
from pathlib import Path

from pydantic import create_model

from pixano.datasets import Dataset, DatasetInfo
from pixano.datasets.entity_attributes import EntityAttribute, with_attributes
from pixano.datasets.io.testing import create_dataset, is_outdated, open_dataset
from pixano.schemas import BBox, Entity, Image, Record, label_field_of


def _dataset(entity: type[Entity]) -> Dataset:
    target = Path(tempfile.mkdtemp()) / "ds"
    dataset = create_dataset(
        target, DatasetInfo(name="ds", record=Record, entity=entity, views={"image": Image}, bbox=BBox)
    )
    dataset.add_records({"records": [Record(id="r1")]})
    dataset.add_data("entities", [entity(id="e1", record_id="r1")], raise_or_warn="none")
    return dataset


class TestLabelFieldOf:
    """The field that names what an entity is — the interface reads it with the same rule."""

    def test_a_known_label_field_comes_first(self) -> None:
        schema = create_model("E", __base__=Entity, color=(str, ""), category=(str, ""))
        assert label_field_of(schema) == "category"

    def test_else_the_first_text_field(self) -> None:
        schema = create_model("E", __base__=Entity, count=(int, 0), color=(str, ""))
        assert label_field_of(schema) == "color"

    def test_a_text_that_may_be_null_is_a_text_field(self) -> None:
        """The attribute that a person declares is one (DATA-80)."""
        category = EntityAttribute(name="category", type="str")
        colour = EntityAttribute(name="colour", type="str")
        assert label_field_of(with_attributes(Entity, [colour, category])) == "category"
        assert label_field_of(with_attributes(Entity, [colour])) == "colour"

    def test_no_other_attribute_that_may_be_null_is(self) -> None:
        others = [
            EntityAttribute(name="category", type="int"),
            EntityAttribute(name="label", type="str", collection=True),
        ]
        assert label_field_of(with_attributes(Entity, others)) is None

    def test_none_when_entities_hold_no_text(self) -> None:
        """nuScenes as imported, a dataset of plain images."""
        assert label_field_of(Entity) is None


class TestEnsureEntityTextField:
    """A job writes a class on what it detects; a dataset without a field to hold it gets one."""

    def test_adds_the_field_to_the_schema_the_table_and_the_description(self) -> None:
        dataset = _dataset(Entity)

        dataset.ensure_entity_text_field("category")

        assert "category" in dataset.open_table("entities").schema.names
        assert label_field_of(dataset.info.entity) == "category"
        reopened = open_dataset(dataset.path)
        assert label_field_of(reopened.info.entity) == "category"
        assert [entity.category for entity in reopened.get_data("entities")] == [""]

    def test_an_entity_with_a_class_can_be_written_afterwards(self) -> None:
        dataset = _dataset(Entity)
        dataset.ensure_entity_text_field("category")

        dataset.add_data(
            "entities", [dataset.info.entity(id="e2", record_id="r1", category="cat")], raise_or_warn="none"
        )

        classes = {entity.id: entity.category for entity in open_dataset(dataset.path).get_data("entities")}
        assert classes == {"e1": "", "e2": "cat"}

    def test_is_idempotent_and_keeps_an_existing_field(self) -> None:
        schema = create_model("VocEntity", __base__=Entity, category=(str, ""))
        dataset = _dataset(schema)

        dataset.ensure_entity_text_field("category")
        dataset.ensure_entity_text_field("category")

        assert dataset.open_table("entities").schema.names.count("category") == 1
        assert open_dataset(dataset.path).info.entity.__name__ == "VocEntity"

    def test_a_field_already_there_writes_nothing(self) -> None:
        """A job calls it once per chunk: a change of the description would make the API reopen the dataset."""
        held = _dataset(Entity)
        open_dataset(held.path).ensure_entity_text_field("category")
        held = open_dataset(held.path)

        open_dataset(held.path).ensure_entity_text_field("category")

        assert not is_outdated(held)


class TestAnotherProcessChangesIt:
    """What a long-lived holder — the API's cache — asks before serving a request."""

    def test_a_dataset_just_read_is_up_to_date(self) -> None:
        assert not is_outdated(_dataset(Entity))

    def test_its_own_writes_do_not_make_it_outdated(self) -> None:
        """Otherwise the API would reopen a dataset after every edit it makes."""
        dataset = _dataset(Entity)

        dataset.ensure_entity_text_field("category")
        dataset.add_data("entities", [dataset.info.entity(id="e2", record_id="r1")], raise_or_warn="none")

        assert not is_outdated(dataset)

    def test_a_field_added_by_another_process_makes_it_outdated(self) -> None:
        held = _dataset(Entity)

        open_dataset(held.path).ensure_entity_text_field("category")

        assert is_outdated(held)
        assert not is_outdated(open_dataset(held.path))
