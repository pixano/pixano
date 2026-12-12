# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Datasets."""

from pytest_bdd import given, parsers

from tests.acceptance.steps.values import TYPES


@given(parsers.parse("a dataset with the images {names:Names}", TYPES), target_fixture="dataset_id")
def a_dataset_with_images(image_dataset, names):
    """Imports a dataset with one record per image. A record has the name of its image as its id."""
    return image_dataset("dataset", [{"id": name} for name in names])


@given(
    parsers.parse('a dataset with the image "{name:Name}", which holds {count:d} boxes', TYPES),
    target_fixture="dataset_id",
)
@given(
    parsers.parse('a dataset with the image "{name:Name}", which holds {count:d} box', TYPES),
    target_fixture="dataset_id",
)
def a_dataset_with_boxes(image_dataset, name, count):
    """Imports a dataset with one image, and that many boxes on it, each on an entity of its own."""
    box = {"kind": "bbox", "coords": [0.1, 0.1, 0.5, 0.5]}
    return image_dataset("dataset", [{"id": name, "entities": [{"annotations": [box]} for _ in range(count)]}])
