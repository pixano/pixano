# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Run each acceptance test as the status of its story says (STORY-12).

- `verified`: the test runs like any other test.
- `tests_locked`: the test runs as a strict expected failure that must fail with an AssertionError.
  A test that passes, or that fails in another way, fails the run: its story's code is not merged,
  or the test fails for a wrong reason, such as an import error or a typo.
- Any other status, no story, a test outside the folder of its story, a marker that skips the test
  or expects it to fail, a test that names no criterion, or a criterion that its story does not
  have: the test fails, and says why.
- A test that skips fails the run.

At the end of the run, a section says for each story which of its criteria are met. In CI, a live
criterion of a `tests_locked` or `verified` story that no test of the run names fails the run.
Elsewhere, the section only warns, so that a developer can run one test.

The conftest.py of this directory imports these hooks. The story rules are in
specs/stories/README.md.
"""

import os
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from tests.acceptance.stories import (
    CRITERION_ID,
    TEST_FOLDER,
    Story,
    StoryError,
    read_story,
    story_files,
)


ACCEPTANCE = ("tests", "acceptance")
MARKER = "criterion"
# The markers that would skip a test, expect it to fail, or have CI deselect it (STORY-16).
BANNED_MARKERS = ("skip", "skipif", "xfail", "slow", "hub")
RULES = "specs/stories/README.md"


@dataclass(frozen=True)
class Acceptance:
    """What the plugin found about one acceptance test.

    Attributes:
        story: The story of the test, when it could be read.
        criteria: The criteria that the test names.
        error: Why the test cannot run, or None.
    """

    story: Story | None
    criteria: tuple[str, ...] = ()
    error: str | None = None


@dataclass
class Run:
    """What the plugin knows of the run, from the collection to the summary.

    Attributes:
        stories: The stories by number, or why a number has no story that can be read.
        tests: The acceptance tests of the run, by node id.
        outcomes: `passed`, `xfailed` or `failed`, by node id, once the test ran.
        conftests: The conftest.py files in test folders, which fail the run (STORY-14).
        uncovered: The live criteria of locked and verified stories that no test of the run names.
    """

    stories: dict[int, Story | str] = field(default_factory=dict)
    tests: dict[str, Acceptance] = field(default_factory=dict)
    outcomes: dict[str, str] = field(default_factory=dict)
    conftests: list[str] = field(default_factory=list)
    uncovered: list[str] = field(default_factory=list)


ITEM = pytest.StashKey[Acceptance]()
RUN = pytest.StashKey[Run]()


def in_ci() -> bool:
    """Tell whether the run is in CI, where the run must cover every criterion."""
    return os.environ.get("CI", "").lower() == "true"


def load_stories(root: Path) -> dict[int, Story | str]:
    """Read every story of the repository, by number, or say why a number cannot be read."""
    stories: dict[int, Story | str] = {}
    for number, paths in story_files(root).items():
        if len(paths) > 1:
            names = ", ".join(path.as_posix() for path in paths)
            stories[number] = f"US-{number} has {len(paths)} story files: {names}. A number names one story (STORY-2)."
            continue
        try:
            stories[number] = read_story(root, paths[0])
        except StoryError as error:
            stories[number] = f"{paths[0].as_posix()} cannot be read: {error}."
    return stories


def acceptance_path(item: pytest.Item, root: Path) -> tuple[str, ...] | None:
    """Return the parts of the path of a test under tests/acceptance/, or None for another test."""
    try:
        parts = item.path.relative_to(root).parts
    except ValueError:
        return None
    return parts if parts[: len(ACCEPTANCE)] == ACCEPTANCE else None


def criteria_of(item: pytest.Function, story: Story) -> tuple[tuple[str, ...], str | None]:
    """Read the criteria that a test names, and say what is wrong with them (STORY-11)."""
    own = [mark for mark in getattr(item.function, "pytestmark", []) if mark.name == MARKER]
    if len(list(item.iter_markers(MARKER))) > len(own):
        return (), f'A test names its criteria with @pytest.mark.{MARKER}("AC-<n>") on its function (STORY-11).'
    if not own:
        return (), f'This test names no criterion of {story.id}: mark it @pytest.mark.{MARKER}("AC-<n>") (STORY-11).'
    criteria: list[str] = []
    for mark in reversed(own):  # In the order they are written.
        if mark.kwargs or len(mark.args) != 1 or not isinstance(mark.args[0], str):
            return (), f'@pytest.mark.{MARKER} takes one criterion, as @pytest.mark.{MARKER}("AC-2") (STORY-11).'
        criterion = mark.args[0]
        if not CRITERION_ID.fullmatch(criterion):
            return (), f"{criterion!r} is no criterion ID: an ID is AC-<n> (STORY-11)."
        if criterion in story.replaced:
            return (), f"{criterion} of {story.id} was replaced: its tests are deleted (STORY-8)."
        if criterion not in story.live:
            return (), f"{story.id} has no {criterion}. A test names only criteria of its own story (STORY-11)."
        if criterion not in criteria:
            criteria.append(criterion)
    return tuple(criteria), None


def classify(item: pytest.Item, parts: tuple[str, ...], run: Run) -> Acceptance:
    """Find the story of an acceptance test, and what keeps the test from running, if anything."""
    folder = TEST_FOLDER.fullmatch(parts[2]) if len(parts) > 3 else None
    if folder is None:
        return Acceptance(
            None, error=f"An acceptance test lives in the folder of its story, tests/acceptance/us_<n>/ ({RULES})."
        )
    number = int(folder.group(1))
    story = run.stories.get(number)
    if story is None:
        return Acceptance(None, error=f"specs/stories/ has no story US-{number}, so its tests cannot run.")
    if isinstance(story, str):
        return Acceptance(None, error=story)
    if story.status == "ready":
        return Acceptance(
            story,
            error=f"{story.id} is ready. The pull request that adds its tests also sets its status: tests_locked in a "
            "tests PR, verified in a verification PR (STORY-6).",
        )
    if story.status == "dropped":
        return Acceptance(story, error=f"{story.id} is dropped: its tests are deleted (STORY-6).")
    if not isinstance(item, pytest.Function):
        return Acceptance(story, error="An acceptance test is a pytest test function.")
    banned = sorted({mark.name for mark in item.iter_markers()} & set(BANNED_MARKERS))
    if banned:
        return Acceptance(
            story,
            error=f"An acceptance test is never skipped, deselected or expected to fail: remove "
            f"{', '.join('@pytest.mark.' + name for name in banned)}. The status of {story.id} decides how its tests "
            "run (STORY-16).",
        )
    criteria, error = criteria_of(item, story)
    return Acceptance(story, criteria, error)


def pytest_configure(config: pytest.Config) -> None:
    """Register the marker that names a criterion."""
    config.addinivalue_line(
        "markers", f'{MARKER}(id): the acceptance criterion of its story that a test checks, as {MARKER}("AC-2").'
    )


def pytest_collection_modifyitems(session: pytest.Session, config: pytest.Config, items: list[pytest.Item]) -> None:
    """Find the story of each acceptance test, and make the tests of a locked story expected failures."""
    root = config.rootpath
    run = Run(stories=load_stories(root))
    config.stash[RUN] = run
    for item in items:
        parts = acceptance_path(item, root)
        if parts is None:
            continue
        acceptance = classify(item, parts, run)
        item.stash[ITEM] = acceptance
        run.tests[item.nodeid] = acceptance
        if acceptance.error is None and acceptance.story is not None and acceptance.story.status == "tests_locked":
            item.add_marker(
                pytest.mark.xfail(
                    strict=True,
                    raises=AssertionError,
                    reason=f"{acceptance.story.id} is tests_locked: the code that makes this test pass is not merged",
                )
            )


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item: pytest.Item) -> None:
    """Fail an acceptance test that cannot run, with the reason."""
    acceptance = item.stash.get(ITEM, None)
    if acceptance is not None and acceptance.error is not None:
        pytest.fail(acceptance.error, pytrace=False)


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[None]) -> Iterator[None]:
    """Fail an acceptance test that skipped, and keep the outcome of each one for the summary."""
    report = yield
    acceptance = item.stash.get(ITEM, None)
    if acceptance is None:
        return report
    if report.skipped and not hasattr(report, "wasxfail"):
        reason = report.longrepr[2] if isinstance(report.longrepr, tuple) else str(report.longrepr)
        report.outcome = "failed"
        report.longrepr = f"An acceptance test never skips (STORY-12, STORY-16). This one skipped: {reason}"
    run = item.config.stash.get(RUN, None)
    if run is not None:
        before = run.outcomes.get(item.nodeid)
        if report.failed:
            run.outcomes[item.nodeid] = "failed"
        elif report.skipped and before != "failed":
            run.outcomes[item.nodeid] = "xfailed"
        elif report.when == "call" and report.passed and before is None:
            run.outcomes[item.nodeid] = "passed"
    return report


def criterion_state(story: Story, criterion: str, run: Run) -> tuple[str, bool]:
    """Say whether a criterion is met in this run, and whether that is as it should be."""
    names = [node for node, test in run.tests.items() if test.story == story and criterion in test.criteria]
    if not names:
        return "no test", False
    outcomes = [run.outcomes.get(name, "not run") for name in names]
    if story.status == "tests_locked":
        if all(outcome == "xfailed" for outcome in outcomes):
            return "waits for its code", True
        broken = sum(outcome != "xfailed" for outcome in outcomes)
        return f"not met, {broken} of {len(outcomes)} tests did not fail as expected", False
    if all(outcome == "passed" for outcome in outcomes):
        return "met", True
    failed = sum(outcome != "passed" for outcome in outcomes)
    return f"NOT MET, {failed} of {len(outcomes)} tests did not pass", False


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """Fail the run, in CI, when a criterion of a locked or verified story has no test in it."""
    run = session.config.stash.get(RUN, None)
    if run is None:
        return
    named = {(test.story.id, criterion) for test in run.tests.values() if test.story for criterion in test.criteria}
    run.uncovered = [
        f"{story.id}: {criterion} has no acceptance test in this run (STORY-11)."
        for story in run.stories.values()
        if isinstance(story, Story) and story.status in ("tests_locked", "verified")
        for criterion in story.live
        if (story.id, criterion) not in named
    ]
    folders = (session.config.rootpath / Path(*ACCEPTANCE)).glob("us_*/**/conftest.py")
    run.conftests = [
        f"{path.relative_to(session.config.rootpath).as_posix()}: a test folder holds no conftest.py (STORY-14)."
        for path in sorted(folders)
    ]
    if (run.conftests or (run.uncovered and in_ci())) and session.exitstatus == pytest.ExitCode.OK:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


def pytest_terminal_summary(terminalreporter, exitstatus: int, config: pytest.Config) -> None:
    """Say, for each story that has tests in the run, which of its criteria are met."""
    run = config.stash.get(RUN, None)
    if run is None or not (run.tests or run.conftests or run.uncovered):
        return
    terminalreporter.section("acceptance criteria")
    stories = {test.story.id: test.story for test in run.tests.values() if test.story is not None}
    for story in sorted(stories.values(), key=lambda story: int(story.id.split("-")[1])):
        if story.status not in ("tests_locked", "verified"):
            terminalreporter.write_line(f"{story.id} ({story.status}): its tests cannot run.", red=True)
            continue
        states = [(criterion, *criterion_state(story, criterion, run)) for criterion in story.live]
        good = all(ok for _, _, ok in states)
        line = ", ".join(f"{criterion} {state}" for criterion, state, _ in states) or "no live criterion"
        terminalreporter.write_line(f"{story.id} ({story.status}): {line}.", green=good, red=not good)
    unclassified = sum(test.story is None for test in run.tests.values())
    if unclassified:
        terminalreporter.write_line(f"{unclassified} acceptance tests have no story that can run them.", red=True)
    for problem in run.conftests:
        terminalreporter.write_line(problem, red=True)
    for problem in run.uncovered:
        if in_ci():
            terminalreporter.write_line(problem, red=True)
        else:
            terminalreporter.write_line(f"{problem} This fails the run in CI.", yellow=True)
