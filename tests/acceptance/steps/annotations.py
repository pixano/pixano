# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Annotations: what a person draws on an image, and the object that it is around."""

from pytest_bdd import then, when

from tests.acceptance.helpers import draw, drawings_beside, sentence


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
    """Checks that the REST API lists the drawing on its image, once, with each value that was sent."""
    assert drawing.answer.status_code == 201, drawing.answer.text
    assert drawings_beside(api, drawing) == [drawing.row]


@then(sentence('its object has the category "{category:Text}"'))
def its_object_has_the_category(api, drawing, category):
    """Checks the category of the object that the drawing is around, as the REST API gives it back."""
    answer = api.get(f"{drawing.dataset}/entities/{drawing.row['entity_id']}")
    assert answer.status_code == 200, answer.text
    assert answer.json().get("category") == category
