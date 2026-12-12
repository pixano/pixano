# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Tests of the step library that runs the stories, tests/acceptance/steps/, and of its catalogue."""

import ast
import inspect
import sys
from collections import Counter

import pytest
from gherkin.parser import Parser
from pytest_bdd import parsers

from tests.acceptance import catalogue, conftest, helpers


MODULES = catalogue.step_modules()
STEPS = [step for module in MODULES for step in catalogue.definitions(module)]
# What a step definition may import besides the standard library (STORY-14).
ALLOWED_IMPORTS = {"pytest", "pytest_bdd", "playwright", "tests.acceptance"}

# A story that uses every step definition once at least, on what the API rules state: API-5, API-6, API-31, API-57.
STORY = """# status: verified
# card: PM-165
# specs: [API-5, API-6, API-31, API-57]
# allowed_paths: []
# replaces: []
@US-1
Feature: Use every step of the library
  As the owner of the step library, I want a story that uses each step, so that I know that each one works.

  @AC-1
  Scenario: Without a sort, the records come in the order of their ids
    Given a dataset with the images "c", "a" and "b"
    When I ask for its records
    Then the answer has the status 200
    And the records come in the order "a", "b" and "c"

  @AC-2
  Scenario: A page holds the records after its offset, and counts them all
    Given a dataset with the images "a", "b" and "c"
    When I ask for 1 of its records, after the first 2
    Then the records come in the order "c"
    And the answer counts 3 records in all

  @AC-3
  Scenario: A page of no record is refused
    Given a dataset with the images "a"
    When I ask for 0 of its records
    Then the answer has the status 422

  @AC-4
  Scenario: A box on a record that does not exist leaves no trace
    Given a dataset with the image "cat-1", which holds 1 box
    When I add a box to the record "dog-404"
    Then the answer has the status 400
    And the dataset holds 1 box

  @AC-5
  Scenario: A box whose coordinates are not numbers leaves no trace
    Given a dataset with the image "cat-1", which holds 2 boxes
    When I add a box to the record "cat-1", with the coordinates "left, top, width, height"
    Then the answer has the status 422
    And the dataset holds 2 boxes

  @AC-6
  Scenario: A box that does not exist is named in the answer
    Given a dataset with the images "cat-1"
    When I ask for the box "box-404"
    Then the answer has the status 404
    And the message names "box-404"
"""


def test_every_step_definition_runs_in_a_story(pytester, monkeypatch):
    monkeypatch.setenv("CI", "true")
    pytester.makeconftest("from tests.acceptance.conftest import *  # noqa: F403\n")
    for relative, source in {
        "specs/stories/US-1-every-step.feature": STORY,
        "tests/acceptance/us_1/test_us_1.py": "from pytest_bdd import scenarios\n\n"
        'scenarios("../../../specs/stories/US-1-every-step.feature")\n',
    }.items():
        path = pytester.path / relative
        path.parent.mkdir(parents=True)
        path.write_text(source)
    result = pytester.runpytest("-p", "no:cacheprovider")
    result.assert_outcomes(passed=6)
    assert result.ret == pytest.ExitCode.OK
    sentences = [step["text"] for child in _scenarios() for step in child["steps"]]
    unused = [step.sentence for step in STEPS if not any(step.parser.is_matching(sentence) for sentence in sentences)]
    assert unused == []


def _scenarios():
    return [child["scenario"] for child in Parser().parse(STORY)["feature"]["children"]]


def test_the_catalogue_is_up_to_date():
    assert (
        catalogue.CATALOGUE.read_text(encoding="utf-8") == catalogue.text()
    ), "tests/acceptance/STEPS.md is out of date. Run `uv run python -m tests.acceptance.catalogue`."


def test_the_catalogue_names_values_without_their_type():
    assert "`I ask for {size} of its records, after the first {offset}`" in catalogue.text()
    assert ":Name" not in catalogue.text()


def test_no_two_step_definitions_have_the_same_sentence():
    """In two modules, they would have one fixture name in conftest.py, and the last import would hide the other."""
    repeated = [
        step for step, count in Counter((step.keyword, step.parser.name) for step in STEPS).items() if count > 1
    ]
    assert repeated == []


@pytest.mark.parametrize("module", MODULES, ids=lambda module: module.__name__.rpartition(".")[2])
def test_the_conftest_imports_every_step_module(module):
    assert {step.function.__name__ for step in catalogue.definitions(module)} <= set(vars(conftest))


@pytest.mark.parametrize("step", STEPS, ids=lambda step: step.sentence)
def test_a_step_definition_can_be_read_in_the_catalogue(step):
    assert step.keyword in ("given", "when", "then")
    assert type(step.parser) in (
        parsers.string,
        parsers.parse,
    ), "A sentence is a plain string or a parsers.parse pattern."
    assert inspect.getdoc(step.function), "The docstring of a step definition says what it does."


def _asserts(node):
    return any(
        isinstance(child, ast.Assert) or (isinstance(child, ast.Attribute) and child.attr in ("raises", "fail"))
        for child in ast.walk(node)
    )


@pytest.mark.parametrize("module", [*MODULES, helpers, conftest], ids=lambda module: module.__name__)
def test_only_a_then_step_asserts(module):
    """STORY-25 for the steps, STORY-14 for the other helpers."""
    then = {step.function.__name__ for step in STEPS if step.keyword == "then"}
    tree = ast.parse(inspect.getsource(module))
    guilty = [getattr(node, "name", ast.unparse(node)) for node in tree.body if _asserts(node)]
    assert set(guilty) <= then


@pytest.mark.parametrize("module", MODULES, ids=lambda module: module.__name__.rpartition(".")[2])
def test_a_step_module_imports_nothing_from_pixano(module):
    imported = []
    for node in ast.walk(ast.parse(inspect.getsource(module))):
        if isinstance(node, ast.Import):
            imported += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            imported.append(node.module or "")
    refused = [
        name
        for name in imported
        if name.partition(".")[0] not in sys.stdlib_module_names
        and not any(name == allowed or name.startswith(allowed + ".") for allowed in ALLOWED_IMPORTS)
    ]
    assert refused == []
