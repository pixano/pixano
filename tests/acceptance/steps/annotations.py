# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Annotations: what a person draws on an image, and the object that it is around."""

from pytest_bdd import then, when

from tests.acceptance.helpers import draw, rows_like, sentence


@when(sentence('I draw {shape:Shape} on an image of "{dataset:Text}"'), target_fixture="drawing")
def draw_on_an_image(api, shape, dataset):
    """Draws the shape on one image of the dataset, around a new object that nothing is said of."""
    return draw(api, shape, dataset)


@when(
    sentence(
        'I draw {shape:Shape} on an image of "{dataset:Text}", around an object of the category "{category:Text}"'
    ),
    target_fixture="drawing",
)
def draw_around_an_object_of_a_category(api, shape, dataset, category):
    """Draws the shape on one image of the dataset, around a new object of that category."""
    return draw(api, shape, dataset, category=category)


@then("what I drew is on that image, as I drew it")
def what_i_drew_is_on_that_image(api, drawing):
    """Checks that the drawing is the only one of its kind that the REST API lists, with each value that was sent."""
    assert drawing.answer.status_code == 201, drawing.answer.text
    assert rows_like(api, drawing, drawing.resource, drawing.row) == [drawing.row]


@then(sentence('its object has the category "{category:Text}"'))
def its_object_has_the_category(api, drawing, category):
    """Checks that the only object that the REST API lists is the one of the drawing, with that category."""
    expected = {"id": drawing.row["entity_id"], "record_id": drawing.row["record_id"], "category": category}
    assert rows_like(api, drawing, "entities", expected) == [expected]
