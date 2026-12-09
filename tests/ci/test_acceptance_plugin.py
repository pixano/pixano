# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Tests of the plugin that runs the acceptance tests as their story says, tests/acceptance/plugin.py.

Each test plants stories and acceptance tests in a project of its own, and runs pytest on it with
the conftest.py of tests/acceptance/.
"""

import textwrap
from collections.abc import Iterable

import pytest


CONFTEST = "from tests.acceptance.conftest import *  # noqa: F403\n"


def _story(
    pytester: pytest.Pytester,
    number: int,
    status: str,
    criteria: Iterable[str] = ("AC-1",),
    replaced: Iterable[str] = (),
    name: str = "a-story",
) -> None:
    lines = [
        "---",
        f"id: US-{number}",
        "title: Something a user can do",
        f"status: {status}",
        "card: PM-1",
        "specs: []",
        "allowed_paths: []",
        "replaces: []",
        "---",
        "",
        f"# US-{number}: Something a user can do",
        "",
        "## Acceptance criteria",
        "",
    ]
    for criterion in criteria:
        lines += [
            f"**{criterion}.** A client sees something.",
            "",
            "- **Given** a",
            "- **When** b",
            "- **Then** c",
            "",
        ]
    for criterion in replaced:
        lines += [f"**{criterion}.** Replaced by [US-99](./US-99-later.md) on 2026-12-09.", ""]
    path = pytester.path / "specs" / "stories" / f"US-{number}-{name}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines))


def _test(pytester: pytest.Pytester, relative: str, source: str) -> None:
    path = pytester.path / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("import pytest\n\n\n" + textwrap.dedent(source))


def _run(pytester: pytest.Pytester, *arguments: str) -> pytest.RunResult:
    pytester.makeconftest(CONFTEST)
    return pytester.runpytest("-p", "no:cacheprovider", "-rA", *arguments)


PASSES = """
    @pytest.mark.criterion("AC-1")
    def test_it():
        assert 1 + 1 == 2
"""

FAILS = """
    @pytest.mark.criterion("AC-1")
    def test_it():
        assert 1 + 1 == 3
"""


@pytest.fixture(autouse=True)
def _not_in_ci(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each test says whether its run is in CI."""
    monkeypatch.delenv("CI", raising=False)


# A verified story.


def test_the_tests_of_a_verified_story_run_as_ordinary_tests(pytester):
    _story(pytester, 1, "verified")
    _test(pytester, "tests/acceptance/us_1/test_one.py", PASSES)
    result = _run(pytester)
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(["*acceptance criteria*", "US-1 (verified): AC-1 met."])


def test_a_failing_test_of_a_verified_story_fails_the_run(pytester):
    _story(pytester, 1, "verified")
    _test(pytester, "tests/acceptance/us_1/test_one.py", FAILS)
    result = _run(pytester)
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["US-1 (verified): AC-1 NOT MET, 1 of 1 tests did not pass."])


# A locked story.


def test_a_failing_assertion_of_a_locked_story_is_an_expected_failure(pytester):
    _story(pytester, 1, "tests_locked")
    _test(pytester, "tests/acceptance/us_1/test_one.py", FAILS)
    result = _run(pytester)
    result.assert_outcomes(xfailed=1)
    assert result.ret == pytest.ExitCode.OK
    result.stdout.fnmatch_lines(["US-1 (tests_locked): AC-1 waits for its code."])


def test_a_passing_test_of_a_locked_story_fails_the_run(pytester):
    _story(pytester, 1, "tests_locked")
    _test(pytester, "tests/acceptance/us_1/test_one.py", PASSES)
    result = _run(pytester)
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*XPASS(strict)*", "US-1 (tests_locked): AC-1 not met, 1 of 1 tests did not fail*"])


@pytest.mark.parametrize(
    "body",
    [
        "missing_name",  # A typo.
        "__import__('pixano_that_does_not_exist')",  # An import error.
        "(_ for _ in ()).throw(RuntimeError('the dataset could not be built'))",  # A helper that failed.
    ],
)
def test_a_locked_test_that_fails_without_an_assertion_fails_the_run(pytester, body):
    _story(pytester, 1, "tests_locked")
    _test(
        pytester, "tests/acceptance/us_1/test_one.py", f'@pytest.mark.criterion("AC-1")\ndef test_it():\n    {body}\n'
    )
    result = _run(pytester)
    result.assert_outcomes(failed=1)


# Stories that cannot run tests. A test that cannot run is an error at its setup, with the reason.


@pytest.mark.parametrize(
    ("status", "message"),
    [
        ("ready", "*US-1 is ready. The pull request that adds its tests also sets its status*"),
        ("dropped", "*US-1 is dropped: its tests are deleted (STORY-6).*"),
    ],
)
def test_the_tests_of_a_ready_or_dropped_story_fail(pytester, status, message):
    _story(pytester, 1, status)
    _test(pytester, "tests/acceptance/us_1/test_one.py", PASSES)
    result = _run(pytester)
    result.assert_outcomes(errors=1)
    result.stdout.fnmatch_lines([message])


def test_the_tests_of_a_story_that_does_not_exist_fail(pytester):
    _story(pytester, 1, "verified")
    _test(pytester, "tests/acceptance/us_2/test_two.py", PASSES)
    result = _run(pytester)
    result.assert_outcomes(errors=1)
    result.stdout.fnmatch_lines(["*specs/stories/ has no story US-2*"])


def test_two_story_files_with_one_number_fail_their_tests(pytester):
    _story(pytester, 1, "verified", name="one")
    _story(pytester, 1, "verified", name="other")
    _test(pytester, "tests/acceptance/us_1/test_one.py", PASSES)
    result = _run(pytester)
    result.assert_outcomes(errors=1)
    result.stdout.fnmatch_lines(["*US-1 has 2 story files*"])


@pytest.mark.parametrize("relative", ["tests/acceptance/test_loose.py", "tests/acceptance/us_01/test_one.py"])
def test_a_test_outside_the_folder_of_its_story_fails(pytester, relative):
    _story(pytester, 1, "verified")
    _test(pytester, relative, PASSES)
    result = _run(pytester)
    result.assert_outcomes(errors=1)
    result.stdout.fnmatch_lines(["*An acceptance test lives in the folder of its story*"])


# The criteria a test names.


@pytest.mark.parametrize(
    ("source", "message"),
    [
        ("def test_it():\n    assert True\n", "*names no criterion of US-1*"),
        ('@pytest.mark.criterion("AC-7")\ndef test_it():\n    assert True\n', "*US-1 has no AC-7*"),
        ('@pytest.mark.criterion("AC-2")\ndef test_it():\n    assert True\n', "*AC-2 of US-1 was replaced*"),
        ('@pytest.mark.criterion("ac-1")\ndef test_it():\n    assert True\n', "*'ac-1' is no criterion ID*"),
        ('@pytest.mark.criterion("AC-1", "AC-2")\ndef test_it():\n    assert True\n', "*takes one criterion*"),
        (
            '@pytest.mark.criterion("AC-1")\nclass TestIt:\n    def test_it(self):\n        assert True\n',
            "*on its function (STORY-11)*",
        ),
    ],
)
def test_a_test_that_names_its_criteria_wrong_fails(pytester, source, message):
    _story(pytester, 1, "verified", criteria=["AC-1"], replaced=["AC-2"])
    _test(pytester, "tests/acceptance/us_1/test_one.py", source)
    result = _run(pytester)
    result.assert_outcomes(errors=1)
    result.stdout.fnmatch_lines([message])


def test_a_test_may_name_several_criteria(pytester):
    _story(pytester, 1, "verified", criteria=["AC-1", "AC-2"])
    source = '@pytest.mark.criterion("AC-1")\n@pytest.mark.criterion("AC-2")\ndef test_it():\n    assert True\n'
    _test(pytester, "tests/acceptance/us_1/test_one.py", source)
    result = _run(pytester)
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(["US-1 (verified): AC-1 met, AC-2 met."])


# An acceptance test never skips.


@pytest.mark.parametrize("marker", ["skip", "xfail", "slow", "hub"])
def test_a_marker_that_skips_or_expects_a_failure_fails_the_test(pytester, marker):
    _story(pytester, 1, "tests_locked")
    _test(pytester, "tests/acceptance/us_1/test_one.py", f"@pytest.mark.{marker}\n{textwrap.dedent(FAILS).lstrip()}")
    result = _run(pytester)
    result.assert_outcomes(errors=1)
    result.stdout.fnmatch_lines([f"*remove @pytest.mark.{marker}*"])


def test_a_test_that_skips_itself_fails(pytester):
    _story(pytester, 1, "verified")
    _test(
        pytester,
        "tests/acceptance/us_1/test_one.py",
        '@pytest.mark.criterion("AC-1")\ndef test_it():\n    pytest.skip("later")\n',
    )
    result = _run(pytester)
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*An acceptance test never skips*later*"])


def test_other_tests_still_skip(pytester):
    _test(
        pytester, "tests/unit/test_unit.py", '@pytest.mark.skip(reason="not here")\ndef test_it():\n    assert False\n'
    )
    result = _run(pytester)
    result.assert_outcomes(skipped=1)
    assert result.ret == pytest.ExitCode.OK


# Every criterion has a test.


def test_a_criterion_without_a_test_warns_outside_ci(pytester):
    _story(pytester, 1, "verified", criteria=["AC-1", "AC-2"])
    _test(pytester, "tests/acceptance/us_1/test_one.py", PASSES)
    result = _run(pytester)
    assert result.ret == pytest.ExitCode.OK
    result.stdout.fnmatch_lines(["US-1 (verified): AC-1 met, AC-2 no test.", "US-1: AC-2 has no acceptance test*CI."])


def test_a_criterion_without_a_test_fails_the_run_in_ci(pytester, monkeypatch):
    monkeypatch.setenv("CI", "true")
    _story(pytester, 1, "verified", criteria=["AC-1", "AC-2"])
    _test(pytester, "tests/acceptance/us_1/test_one.py", PASSES)
    result = _run(pytester)
    assert result.ret == pytest.ExitCode.TESTS_FAILED
    result.stdout.fnmatch_lines(["US-1: AC-2 has no acceptance test in this run (STORY-11)."])


def test_a_locked_story_with_no_test_fails_the_run_in_ci(pytester, monkeypatch):
    monkeypatch.setenv("CI", "true")
    _story(pytester, 1, "tests_locked")
    _test(pytester, "tests/unit/test_unit.py", "def test_it():\n    assert True\n")
    result = _run(pytester)
    assert result.ret == pytest.ExitCode.TESTS_FAILED
    result.stdout.fnmatch_lines(["US-1: AC-1 has no acceptance test in this run (STORY-11)."])


def test_a_ready_story_needs_no_test_in_ci(pytester, monkeypatch):
    monkeypatch.setenv("CI", "true")
    _story(pytester, 1, "ready")
    _test(pytester, "tests/unit/test_unit.py", "def test_it():\n    assert True\n")
    result = _run(pytester)
    assert result.ret == pytest.ExitCode.OK


def test_a_conftest_in_a_test_folder_fails_the_run(pytester):
    _story(pytester, 1, "verified")
    _test(pytester, "tests/acceptance/us_1/test_one.py", PASSES)
    (pytester.path / "tests/acceptance/us_1/conftest.py").write_text("")
    result = _run(pytester)
    assert result.ret == pytest.ExitCode.TESTS_FAILED
    result.stdout.fnmatch_lines(["tests/acceptance/us_1/conftest.py: a test folder holds no conftest.py (STORY-14)."])


# The fixtures, through a test that a story would have.


def test_an_acceptance_test_imports_a_dataset_and_reads_it_through_the_api(pytester):
    _story(pytester, 1, "verified")
    _test(
        pytester,
        "tests/acceptance/us_1/test_one.py",
        """
        @pytest.mark.criterion("AC-1")
        def test_it(api, image_dataset, pixano):
            box = {"kind": "bbox", "coords": [0.1, 0.1, 0.5, 0.5]}
            cat = {"id": "cat-1", "entities": [{"attrs": {"category": "cat"}, "annotations": [box]}]}
            dataset_id = image_dataset("pets", [cat, {"id": "dog-1", "size": [32, 32]}])

            answer = api.get(f"/datasets/{dataset_id}/records")

            assert answer.status_code == 200
            assert sorted(record["id"] for record in answer.json()["items"]) == ["cat-1", "dog-1"]
            assert api.get("/datasets/" + dataset_id + "/bboxes").json()["total"] == 1
            assert api.get("/health/live").json() == {"status": "ok"}
            assert pixano("data", "formats").returncode == 0
        """,
    )
    result = _run(pytester)
    result.assert_outcomes(passed=1)


def test_a_dataset_that_cannot_be_imported_raises_a_setup_error(tmp_path):
    """A test of a locked story whose data cannot be built fails the run: SetupError is no AssertionError."""
    from tests.acceptance.helpers import SetupError, checked, import_dataset, run_pixano, write_image_source

    data_dir = tmp_path / "data"
    checked(run_pixano("init", str(data_dir), cwd=tmp_path), "pixano init")
    source = write_image_source(tmp_path / "broken", "broken", [{"id": "a"}], schema={"annotations": ["no_such_kind"]})
    with pytest.raises(SetupError, match="The import of broken failed"):
        import_dataset(data_dir, source, cwd=tmp_path)
    assert not issubclass(SetupError, AssertionError)
