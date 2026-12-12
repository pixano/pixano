# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Answers of the REST API."""

from pytest_bdd import parsers, then

from tests.acceptance.steps.values import TYPES


@then(parsers.parse("the answer has the status {status:d}"))
def the_answer_has_the_status(answer, status):
    """Checks the HTTP status code of the last answer."""
    assert answer.status_code == status, answer.text


@then(parsers.parse('the message names "{name:Name}"', TYPES))
def the_message_names(answer, name):
    """Checks that the error message of the last answer holds this name."""
    assert name in answer.text
