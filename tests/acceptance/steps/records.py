# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Records."""

from pytest_bdd import parsers, then, when

from tests.acceptance.steps.values import TYPES


@when("I ask for its records", target_fixture="answer")
def ask_for_the_records(api, dataset_id):
    """Asks the REST API for the records of the dataset, with no page size and no sort."""
    return api.get(f"/datasets/{dataset_id}/records")


@when(parsers.parse("I ask for {size:d} of its records"), target_fixture="answer")
def ask_for_a_page_of_records(api, dataset_id, size):
    """Asks the REST API for the first records of the dataset, that many at most."""
    return api.get(f"/datasets/{dataset_id}/records", params={"limit": size})


@when(parsers.parse("I ask for {size:d} of its records, after the first {offset:d}"), target_fixture="answer")
def ask_for_a_later_page_of_records(api, dataset_id, size, offset):
    """Asks the REST API for that many records at most, once it has left out the first ones."""
    return api.get(f"/datasets/{dataset_id}/records", params={"limit": size, "offset": offset})


@then(parsers.parse("the records come in the order {names:Names}", TYPES))
def the_records_come_in_the_order(answer, names):
    """Checks that the last answer holds these records and no other, in this order."""
    assert [record["id"] for record in answer.json().get("items", [])] == names


@then(parsers.parse("the answer counts {count:d} records in all"))
def the_answer_counts_records(answer, count):
    """Checks the total that the last answer gives, whatever the size of its page."""
    assert answer.json().get("total") == count
