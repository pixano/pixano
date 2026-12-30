# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Tests of the plugin that runs the scenarios of the stories as their status says, tests/acceptance/plugin.py.

Each test plants stories and their test folders in a project of its own, and runs pytest on it with
the conftest.py of tests/acceptance/, plus a few steps that need no dataset.
"""

import pytest

from tests.acceptance.helpers import SetupError, checked, import_dataset, run_pixano, write_image_source


CONFTEST = """
import pytest
from pytest_bdd import given, parsers, then, when

from tests.acceptance.conftest import *  # noqa: F403


@given("a start")
def a_start():
    pass


@given("a start that asserts")
def a_start_that_asserts():
    assert False


@given("a start that cannot be built")
def a_start_that_cannot_be_built():
    raise RuntimeError("the dataset could not be built")


@when("a client asks")
def a_client_asks():
    pass


@when("a client skips")
def a_client_skips():
    pytest.skip("later")


@when("a client expects a failure")
def a_client_expects_a_failure():
    pytest.xfail("later")


@when("a client marks its test")
def a_client_marks_its_test(request):
    request.node.add_marker(pytest.mark.xfail(reason="later"))


@when("a client leaves")
def a_client_leaves():
    pytest.exit("later", returncode=0)


@then("it works")
def it_works():
    pass


@then("it fails")
def it_fails():
    assert 1 + 1 == 3


@then("it has a typo")
def it_has_a_typo():
    missing_name


@then(parsers.parse("{left:d} is {right:d}"))
def it_is(left, right):
    assert left == right


@then("two steps read this")
def one():
    pass


@then(parsers.parse("two steps read {what}"))
def two(what):
    pass
"""

WORKS = "Given a start\nWhen a client asks\nThen it works"
FAILS = "Given a start\nWhen a client asks\nThen it fails"


def _scenario(criterion: str, steps: str = WORKS, name: str | None = None) -> str:
    return f"@{criterion}\nScenario: {name or 'The result ' + criterion}\n{steps}\n"


def _story(
    pytester: pytest.Pytester, number: int, status: str, *scenarios: str, tag: str | None = None, name: str = "a-story"
) -> None:
    """Write a story file. Without scenarios, the story has one criterion, AC-1, that is met."""
    path = pytester.path / "specs" / "stories" / f"US-{number}-{name}.feature"
    path.parent.mkdir(parents=True, exist_ok=True)
    header = f"# status: {status}\n# card: PM-1\n# specs: []\n# allowed_paths: []\n# replaces: []\n"
    feature = f"{tag or f'@US-{number}'}\nFeature: Something a user can do\n  As a user, I want it.\n\n"
    path.write_text(header + feature + "\n".join(scenarios or [_scenario("AC-1")]))


def _write(pytester: pytest.Pytester, relative: str, source: str) -> None:
    path = pytester.path / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source)


def _bind(pytester: pytest.Pytester, number: int, more: str = "", name: str = "a-story") -> None:
    """Write the module that binds the scenarios of a story."""
    _write(
        pytester,
        f"tests/acceptance/us_{number}/test_us_{number}.py",
        f'"""The scenarios of US-{number}."""\n\nfrom pytest_bdd import scenarios\n\n\n'
        f'scenarios("../../../specs/stories/US-{number}-{name}.feature")\n{more}',
    )


def _run(pytester: pytest.Pytester, *arguments: str) -> pytest.RunResult:
    pytester.makeconftest(CONFTEST)
    return pytester.runpytest("-p", "no:cacheprovider", "-rA", *arguments)


@pytest.fixture(autouse=True)
def _not_in_ci(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each test says whether its run is in CI."""
    monkeypatch.delenv("CI", raising=False)


# A verified story.


def test_the_scenarios_of_a_verified_story_run_as_ordinary_tests(pytester):
    _story(pytester, 1, "verified", _scenario("AC-1"), _scenario("AC-2"))
    _bind(pytester, 1)
    result = _run(pytester)
    result.assert_outcomes(passed=2)
    assert result.ret == pytest.ExitCode.OK
    result.stdout.fnmatch_lines(["*acceptance criteria*", "US-1 (verified): AC-1 met, AC-2 met."])


def test_a_failing_scenario_of_a_verified_story_fails_the_run(pytester):
    _story(pytester, 1, "verified", _scenario("AC-1", FAILS))
    _bind(pytester, 1)
    result = _run(pytester)
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["US-1 (verified): AC-1 NOT MET."])


OUTLINE = """@AC-1
Scenario Outline: A number is itself
  Then <left> is <right>

  Examples:
    | left | right |
    | 1    | 1     |
    | 1    | {last} |
"""


@pytest.mark.parametrize(("last", "state"), [("1", "met"), ("2", "NOT MET on 1 of its 2 examples")])
def test_a_criterion_is_met_when_every_row_of_its_examples_passes(pytester, last, state):
    _story(pytester, 1, "verified", OUTLINE.format(last=last))
    _bind(pytester, 1)
    _run(pytester).stdout.fnmatch_lines([f"US-1 (verified): AC-1 {state}."])


def test_a_verified_story_whose_criteria_were_all_replaced_has_nothing_to_run(pytester, monkeypatch):
    monkeypatch.setenv("CI", "true")
    _story(pytester, 1, "verified", "# AC-1: Replaced by US-2 on 2026-12-12.\n")
    _bind(pytester, 1)
    _story(pytester, 2, "verified")
    _bind(pytester, 2)
    result = _run(pytester)
    result.assert_outcomes(passed=1)
    assert result.ret == pytest.ExitCode.OK


# A locked story.


def test_a_failing_check_of_a_locked_story_is_an_expected_failure(pytester):
    _story(pytester, 1, "tests_locked", _scenario("AC-1", FAILS))
    _bind(pytester, 1)
    result = _run(pytester)
    result.assert_outcomes(xfailed=1)
    assert result.ret == pytest.ExitCode.OK
    result.stdout.fnmatch_lines(["US-1 (tests_locked): AC-1 waits for its code."])


def test_a_passing_scenario_of_a_locked_story_fails_the_run(pytester):
    _story(pytester, 1, "tests_locked")
    _bind(pytester, 1)
    result = _run(pytester)
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*XPASS(strict)*", "US-1 (tests_locked): AC-1 did not fail as expected."])


@pytest.mark.parametrize(
    "steps",
    [
        "Then it has a typo",
        "Given a start that cannot be built\nThen it fails",
        "Given a start that asserts\nThen it fails",
    ],
)
def test_a_locked_scenario_that_fails_for_a_wrong_reason_fails_the_run(pytester, steps):
    _story(pytester, 1, "tests_locked", _scenario("AC-1", steps))
    _bind(pytester, 1)
    result = _run(pytester)
    result.assert_outcomes(failed=1)
    result.stdout.no_fnmatch_line("*An acceptance test never skips*")  # The run shows the error itself.


# The sentences.


@pytest.mark.parametrize("status", ["tests_locked", "verified"])
@pytest.mark.parametrize(
    ("sentence", "message"),
    [
        ("nothing reads this", "*No step definition reads this sentence (STORY-11): And nothing reads this*"),
        ("two steps read this", "*2 step definitions read this sentence (STORY-25): And two steps read this*"),
    ],
)
def test_each_sentence_is_read_by_one_step_definition(pytester, status, sentence, message):
    """Even after a check that fails, where pytest-bdd would not look."""
    _story(pytester, 1, status, _scenario("AC-1", f"{FAILS}\nAnd {sentence}"))
    _bind(pytester, 1)
    result = _run(pytester)
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines([message])


def test_only_a_then_step_asserts(pytester):
    _story(pytester, 1, "verified", _scenario("AC-1", "Given a start that asserts\nThen it works"))
    _bind(pytester, 1)
    _run(pytester).stdout.fnmatch_lines(["*Only a Then step asserts (STORY-25)*Given a start that asserts*"])


# Stories that cannot run tests. A test that cannot run is an error at its setup, with the reason.


@pytest.mark.parametrize(
    ("status", "message"),
    [
        ("ready", "*US-1 is ready. The pull request that adds its tests also sets its status*"),
        ("dropped", "*US-1 is dropped: its tests are deleted (STORY-6).*"),
    ],
)
def test_the_scenarios_of_a_ready_or_dropped_story_fail(pytester, status, message):
    _story(pytester, 1, status)
    _bind(pytester, 1)
    result = _run(pytester)
    result.assert_outcomes(errors=1)
    result.stdout.fnmatch_lines([message])


def test_two_story_files_with_one_number_fail_their_tests(pytester):
    _story(pytester, 1, "verified")
    _story(pytester, 1, "verified", name="other")
    _bind(pytester, 1)
    result = _run(pytester)
    result.assert_outcomes(errors=1)
    result.stdout.fnmatch_lines(["*US-1 has 2 story files*"])


@pytest.mark.parametrize(
    ("relative", "message"),
    [
        ("tests/acceptance/test_loose.py", "*An acceptance test lives in the folder of its story*"),
        ("tests/acceptance/us_01/test_us_01.py", "*An acceptance test lives in the folder of its story*"),
        ("tests/acceptance/us_2/test_us_2.py", "*specs/stories/ has no story US-2*"),
        ("tests/acceptance/us_1/test_us_1.py", "*This test is no scenario of US-1*"),
    ],
)
def test_a_test_that_is_no_scenario_of_its_story_fails(pytester, relative, message):
    _story(pytester, 1, "verified")
    _write(pytester, relative, "def test_it():\n    pass\n")
    result = _run(pytester)
    result.assert_outcomes(errors=1)
    result.stdout.fnmatch_lines([message])


@pytest.mark.parametrize(
    ("scenarios", "tag", "message"),
    [
        ([_scenario("AC-1")], "@US-2", "*its feature carries @US-2, and needs one tag, @US-1 (STORY-23)*"),
        ([_scenario("AC-1")], "@US-1 @slow", "*its feature carries @US-1 and @slow*"),
        (["Scenario: No tag\n" + WORKS], None, "*'No tag' carries no tag, and needs one tag, @AC-<n>*"),
        (["@skip\n" + _scenario("AC-1")], None, "*carries @skip and @AC-1, and needs one tag*"),
        ([_scenario("AC-1"), _scenario("AC-1", name="Again")], None, "*it has AC-1 twice*"),
        ([_scenario("AC-1", name="A"), _scenario("AC-2", name="A")], None, "*two of its scenarios are named 'A'*"),
        (["@skip\nRule: A rule\n" + _scenario("AC-1")], None, "*a rule carries @skip*"),
        (
            [OUTLINE.format(last="1").replace("  Examples:", "  @skip\n  Examples:")],
            None,
            "*a table of examples carries @skip*",
        ),
    ],
)
def test_a_story_with_a_tag_or_a_name_that_would_change_its_run_fails(pytester, scenarios, tag, message):
    _story(pytester, 1, "verified", *scenarios, tag=tag)
    _bind(pytester, 1)
    result = _run(pytester)
    assert result.ret != pytest.ExitCode.OK
    assert "passed" not in result.parseoutcomes()
    result.stdout.fnmatch_lines([message])


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("# status: ready\nNot Gherkin\n", "*cannot be read: it is not valid Gherkin (STORY-3)*"),
        ("# status: ready\n", "*cannot be read: it has no feature (STORY-3)*"),
        ("# status: done\n@US-1\nFeature: A\n", "*its header has the status done, and needs one of ready*"),
        ("@US-1\nFeature: A\n  # status: ready\n", "*its header has the status none*"),
        ("# language: fr\n# status: ready\n@US-1\nFonctionnalité: A\n", "*not the English ones of Gherkin*"),
    ],
)
def test_a_story_that_cannot_be_read_fails_the_run_in_ci(pytester, monkeypatch, text, message):
    """Even before it has tests: this is how a story pull request learns it."""
    _write(pytester, "specs/stories/US-1-a-story.feature", text)
    _write(pytester, "tests/unit/test_unit.py", "def test_it():\n    pass\n")
    result = _run(pytester)
    assert result.ret == pytest.ExitCode.OK
    result.stdout.fnmatch_lines([message])
    monkeypatch.setenv("CI", "true")
    assert _run(pytester).ret == pytest.ExitCode.TESTS_FAILED


# An acceptance test never skips.


@pytest.mark.parametrize("marker", ["skip", "xfail", "slow", "hub"])
def test_a_marker_that_skips_or_expects_a_failure_fails_the_scenario(pytester, marker):
    _story(pytester, 1, "tests_locked", _scenario("AC-1", FAILS))
    _bind(pytester, 1, more=f"pytestmark = __import__('pytest').mark.{marker}\n")
    result = _run(pytester)
    result.assert_outcomes(errors=1)
    result.stdout.fnmatch_lines([f"*remove @pytest.mark.{marker}*"])


@pytest.mark.parametrize("status", ["tests_locked", "verified"])
@pytest.mark.parametrize("step", ["a client skips", "a client expects a failure"])
def test_a_scenario_that_gives_itself_up_fails_the_run(pytester, status, step):
    """pytest.xfail() would pass for the failure that a locked story waits for, and leave a verified one green."""
    _story(pytester, 1, status, _scenario("AC-1", f"When {step}\nThen it fails"))
    _bind(pytester, 1)
    result = _run(pytester)
    result.assert_outcomes(failed=1)
    assert result.ret == pytest.ExitCode.TESTS_FAILED
    result.stdout.fnmatch_lines(["*An acceptance test never skips, and never expects its own failure*later*"])


def test_a_scenario_that_marks_itself_as_an_expected_failure_fails_the_run(pytester):
    _story(pytester, 1, "verified", _scenario("AC-1", "When a client marks its test\nThen it fails"))
    _bind(pytester, 1)
    result = _run(pytester)
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["US-1 (verified): AC-1 NOT MET."])


def test_a_run_that_a_step_ends_early_does_not_succeed(pytester):
    """Whatever pytest says of the run: the scenario was collected, and it did not pass."""
    _story(pytester, 1, "verified", _scenario("AC-1", "When a client leaves\nThen it fails"))
    _bind(pytester, 1)
    assert _run(pytester).ret == pytest.ExitCode.TESTS_FAILED


def test_listing_the_tests_is_no_failure(pytester):
    _story(pytester, 1, "verified")
    _bind(pytester, 1)
    assert _run(pytester, "--collect-only").ret == pytest.ExitCode.OK


def test_other_tests_still_skip(pytester):
    _write(pytester, "tests/unit/test_unit.py", "import pytest\n\n\ndef test_it():\n    pytest.skip('not here')\n")
    result = _run(pytester)
    result.assert_outcomes(skipped=1)
    assert result.ret == pytest.ExitCode.OK


# Every criterion is checked.


def test_a_story_left_out_of_the_run_fails_it_in_ci_only(pytester, monkeypatch):
    _story(pytester, 1, "verified")
    _bind(pytester, 1)
    _story(pytester, 2, "tests_locked", _scenario("AC-1", FAILS), _scenario("AC-2", FAILS))
    result = _run(pytester)
    assert result.ret == pytest.ExitCode.OK
    result.stdout.fnmatch_lines(["US-1 (verified): AC-1 met.", "This run leaves out 2 criteria. CI checks them all."])
    monkeypatch.setenv("CI", "true")
    result = _run(pytester)
    assert result.ret == pytest.ExitCode.TESTS_FAILED
    result.stdout.fnmatch_lines(["US-2: the scenario of AC-2 is not in this run (STORY-11)."])


def test_a_ready_story_needs_no_test_in_ci(pytester, monkeypatch):
    monkeypatch.setenv("CI", "true")
    _story(pytester, 1, "ready", _scenario("AC-1", "Given a sentence that no step reads yet"))
    _write(pytester, "tests/unit/test_unit.py", "def test_it():\n    pass\n")
    assert _run(pytester).ret == pytest.ExitCode.OK


# The test folder.


@pytest.mark.parametrize(
    ("relative", "source", "message"),
    [
        ("conftest.py", "", "*us_1/conftest.py: a test folder holds only test_us_1.py and __init__.py (STORY-14)."),
        ("more/test_more.py", "", "*us_1/more/test_more.py: a test folder holds only*"),
        ("__init__.py", "import os\n", "*us_1/__init__.py: the __init__.py of a test folder holds no code*"),
    ],
)
def test_a_test_folder_holds_only_its_binding_module(pytester, relative, source, message):
    _story(pytester, 1, "verified")
    _bind(pytester, 1)
    _write(pytester, f"tests/acceptance/us_1/{relative}", source)
    result = _run(pytester)
    assert result.ret == pytest.ExitCode.TESTS_FAILED
    result.stdout.fnmatch_lines([message])


def test_a_test_folder_may_have_an_empty_init(pytester):
    _story(pytester, 1, "verified")
    _bind(pytester, 1)
    _write(pytester, "tests/acceptance/us_1/__init__.py", '# A header.\n"""The scenarios of US-1."""\n')
    assert _run(pytester).ret == pytest.ExitCode.OK


@pytest.mark.parametrize(
    "more",
    [
        "from pytest_bdd import then\n\n\n@then('it fails')\ndef _():\n    pass\n",  # A step of its own.
        "def pytest_generate_tests(metafunc):\n    pass\n",  # A hook.
        "pytest_plugins = []\n",
    ],
)
def test_a_binding_module_does_nothing_else(pytester, more):
    _story(pytester, 1, "verified")
    _bind(pytester, 1, more=more)
    result = _run(pytester)
    assert result.ret == pytest.ExitCode.TESTS_FAILED
    result.stdout.fnmatch_lines(["*us_1/test_us_1.py: this module does one thing*"])


def test_a_binding_module_binds_its_own_story(pytester):
    """Both stories have an AC-1: the scenario of the one would pass for the other."""
    _story(pytester, 1, "verified", _scenario("AC-1", FAILS))
    _story(pytester, 2, "verified")
    _bind(pytester, 2)
    _write(
        pytester,
        "tests/acceptance/us_1/test_us_1.py",
        'from pytest_bdd import scenarios\n\nscenarios("../../../specs/stories/US-2-a-story.feature")\n',
    )
    result = _run(pytester)
    assert result.ret == pytest.ExitCode.TESTS_FAILED
    result.stdout.fnmatch_lines(["*us_1/test_us_1.py: this module does one thing*US-1-<slug>.feature*"])


# The fixtures and the helpers.


def test_a_step_imports_a_dataset_and_reads_it_through_the_api_and_the_command_line(pytester):
    _story(pytester, 1, "verified", _scenario("AC-1", "Given a library\nWhen a client asks\nThen it can be read"))
    _bind(pytester, 1)
    steps = """
@given("a library", target_fixture="dataset_id")
def a_library(image_dataset):
    box = {"kind": "bbox", "coords": [0.1, 0.1, 0.5, 0.5]}
    cat = {"id": "cat-1", "entities": [{"attrs": {"category": "cat"}, "annotations": [box]}]}
    return image_dataset("pets", [cat, {"id": "dog-1", "size": [32, 32]}])


@then("it can be read")
def it_can_be_read(api, pixano, dataset_id):
    records = api.get(f"/datasets/{dataset_id}/records").json()["items"]
    assert sorted(record["id"] for record in records) == ["cat-1", "dog-1"]
    assert api.get(f"/datasets/{dataset_id}/bboxes").json()["total"] == 1
    assert pixano("data", "formats").returncode == 0
"""
    pytester.makeconftest(CONFTEST + steps)
    pytester.runpytest("-p", "no:cacheprovider").assert_outcomes(passed=1)


def test_a_dataset_that_cannot_be_imported_raises_a_setup_error(tmp_path):
    """A locked scenario whose data cannot be built fails the run: SetupError is no AssertionError."""
    data_dir = tmp_path / "data"
    checked(run_pixano("init", str(data_dir), cwd=tmp_path), "pixano init")
    source = write_image_source(tmp_path / "broken", "broken", [{"id": "a"}], schema={"annotations": ["no_such_kind"]})
    with pytest.raises(SetupError, match="The import of broken failed"):
        import_dataset(data_dir, source, cwd=tmp_path)
    assert not issubclass(SetupError, AssertionError)
