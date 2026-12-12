# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Boxes."""

from pytest_bdd import parsers, then, when

from tests.acceptance.steps.values import TYPES


# What a person's box carries besides its id, its record, its entity and its coordinates.
A_PERSONS_BOX = {
    "source_type": "ground_truth",
    "source_name": "Ground Truth",
    "view_id": "image",
    "format": "xywh",
    "is_normalized": True,
    "confidence": 1.0,
}


def add_box(api, dataset_id, record, coordinates):
    """Send a new box to the REST API, as a person would draw it."""
    box = {**A_PERSONS_BOX, "id": "box-new", "record_id": record, "entity_id": "entity-new", "coords": coordinates}
    return api.post(f"/datasets/{dataset_id}/bboxes", json=box)


@when(parsers.parse('I add a box to the record "{record:Name}"', TYPES), target_fixture="answer")
def add_a_box_to_a_record(api, dataset_id, record):
    """Adds a box with valid coordinates to the record that has this id, whether it exists or not."""
    return add_box(api, dataset_id, record, [0.1, 0.2, 0.3, 0.4])


@when(
    parsers.parse('I add a box to the record "{record:Name}", with the coordinates "{coordinates:Name}"', TYPES),
    target_fixture="answer",
)
def add_a_box_with_coordinates(api, dataset_id, record, coordinates):
    """Adds a box with the coordinates as they are written, separated by commas: "left, top, width, height"."""
    return add_box(api, dataset_id, record, coordinates.split(", "))


@when(parsers.parse('I ask for the box "{box:Name}"', TYPES), target_fixture="answer")
def ask_for_a_box(api, dataset_id, box):
    """Asks the REST API for the box that has this id."""
    return api.get(f"/datasets/{dataset_id}/bboxes/{box}")


@then(parsers.parse("the dataset holds {count:d} boxes"))
@then(parsers.parse("the dataset holds {count:d} box"))
def the_dataset_holds_boxes(api, dataset_id, count):
    """Asks the REST API for the boxes of the dataset, and checks how many it counts."""
    assert api.get(f"/datasets/{dataset_id}/bboxes").json().get("total") == count
