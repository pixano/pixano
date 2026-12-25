# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================


import pytest

from pixano.datasets.dataset_features_values import Constraint, DatasetFeaturesValues


STATUS = Constraint("status", True, ["new", "done"])
SPLIT = Constraint("split", False, ["train"])
LABEL = Constraint("label", True, ["car", 3, 0.5, True])


def test_the_constraints_of_each_table_are_under_its_group() -> None:
    values = DatasetFeaturesValues.by_group(
        {"records": [STATUS, SPLIT], "bboxes": [LABEL], "gone": [STATUS]},
        {"records": "records", "bboxes": "annotations"},
    )

    assert values == DatasetFeaturesValues(records={"records": [STATUS, SPLIT]}, annotations={"bboxes": [LABEL]})
    assert values.by_table() == {"records": [STATUS, SPLIT], "bboxes": [LABEL]}


def test_a_constraint_takes_the_place_of_that_of_its_field_and_leaves_the_others_as_they_were() -> None:
    before = DatasetFeaturesValues(records={"records": [STATUS, SPLIT]})
    replaced = Constraint("status", False, ["new"])

    assert before.constraining("records", "records", replaced).by_table() == {"records": [replaced, SPLIT]}
    assert before.constraining("annotations", "bboxes", LABEL).by_table() == {
        "records": [STATUS, SPLIT],
        "bboxes": [LABEL],
    }
    assert before.by_table() == {"records": [STATUS, SPLIT]}


def test_a_group_that_takes_none_is_refused() -> None:
    with pytest.raises(ValueError, match="record_statistics takes no constraint"):
        DatasetFeaturesValues().constraining("statistics", "record_statistics", STATUS)
