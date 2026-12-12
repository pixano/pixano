# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Run each acceptance test as the status of its story says (STORY-12).

An acceptance test is a scenario of a story, which pytest-bdd runs. A scenario outline is one test
per row of its examples.

- `verified`: the scenario runs like any other test.
- `tests_locked`: the scenario runs as a strict expected failure that must fail with an
  AssertionError, in a `Then` step. A scenario that passes, or that fails in another way, fails the
  run: the code of its story is not merged, or it fails for a wrong reason, such as a typo.
- Any other status, no story, a test that is no scenario of its story, or a marker that skips the
  test or expects it to fail: the test fails, and says why.
- A sentence that no step definition reads, or that two read, fails the scenario before it starts.
- A test that skips fails the run, and so does one that gives itself up with `pytest.xfail()`.
- A test folder that holds more than the module that binds its scenarios fails the run.

At the end of the run, a section says for each story which of its criteria are met. In CI, a live
criterion of a `tests_locked` or `verified` story that the run did not check fails the run, and so
does a story that cannot be read. Elsewhere, the section only warns, so that a developer can run
one story. A run never succeeds when this section says that a criterion it checked is not as it
should be.

The conftest.py of this directory imports these hooks. The story rules are in
specs/stories/README.md.
"""

import os
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from weakref import WeakKeyDictionary

import pytest
from pytest_bdd.parser import Scenario, Step
from pytest_bdd.scenario import find_fixturedefs_for_step

from tests.acceptance.helpers import SetupError
from tests.acceptance.stories import (
    CRITERION_TAG,
    TEST_FOLDER,
    Story,
    StoryError,
    folder_problems,
    read_story,
    story_files,
)


ACCEPTANCE = ("tests", "acceptance")
# The markers that would skip a test, expect it to fail, or have CI deselect it (STORY-16).
BANNED_MARKERS = ("skip", "skipif", "xfail", "slow", "hub")
RULES = "specs/stories/README.md"


@dataclass(frozen=True)
class Acceptance:
    """What the plugin found about one acceptance test.

    Attributes:
        story: The story of the test, when it could be read.
        criterion: The criterion that the test checks, when it is a scenario of its story.
        error: Why the test cannot run, or None.
    """

    story: Story | None
    criterion: str | None = None
    error: str | None = None


@dataclass
class Run:
    """What the plugin knows of the run, from its start to the summary.

    Attributes:
        stories: The stories by number, or why a number has no story that can be read.
        tests: The acceptance tests of the run, by node id.
        outcomes: `passed`, `xfailed` or `failed`, by node id, once the test ran.
        problems: What is wrong with the test folders, which fails the run (STORY-14).
        unreadable: The stories that cannot be read, which CI refuses.
        unchecked: The live criteria of locked and verified stories whose scenario is not in the run,
            which CI refuses.
    """

    stories: dict[int, Story | str] = field(default_factory=dict)
    tests: dict[str, Acceptance] = field(default_factory=dict)
    outcomes: dict[str, str] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)
    unreadable: list[str] = field(default_factory=list)
    unchecked: list[str] = field(default_factory=list)


ITEM = pytest.StashKey[Acceptance]()
RUN = pytest.StashKey[Run]()
# The criterion of each scenario that pytest-bdd bound, by its test function.
CRITERIA: WeakKeyDictionary[Callable[..., Any], str] = WeakKeyDictionary()


def in_ci() -> bool:
    """Tell whether the run is in CI, where the run must check every criterion."""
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


def acceptance_path(path: Path, root: Path) -> tuple[str, ...] | None:
    """Return the parts of a path under tests/acceptance/, or None for another path."""
    try:
        parts = path.relative_to(root).parts
    except ValueError:
        return None
    return parts if parts[: len(ACCEPTANCE)] == ACCEPTANCE else None


def classify(item: pytest.Item, parts: tuple[str, ...], run: Run) -> Acceptance:
    """Find the story and the criterion of an acceptance test, and what keeps it from running, if anything."""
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
    criterion = CRITERIA.get(item.function) if isinstance(item, pytest.Function) else None
    if criterion not in story.criteria:
        return Acceptance(
            story,
            error=f"This test is no scenario of {story.id}. The scenarios of a story are its only acceptance tests "
            "(STORY-11).",
        )
    banned = sorted({mark.name for mark in item.iter_markers()} & set(BANNED_MARKERS))
    if banned:
        return Acceptance(
            story,
            error=f"An acceptance test is never skipped, deselected or expected to fail: remove "
            f"{', '.join('@pytest.mark.' + name for name in banned)}. The status of {story.id} decides how its tests "
            "run (STORY-16).",
        )
    return Acceptance(story, criterion)


def pytest_configure(config: pytest.Config) -> None:
    """Read the stories before the tests are collected."""
    config.stash[RUN] = Run(stories=load_stories(config.rootpath))


def pytest_ignore_collect(collection_path: Path, config: pytest.Config) -> bool | None:
    """Leave out the folder of a verified story whose criteria were all replaced: it has no scenario left."""
    parts = acceptance_path(collection_path, config.rootpath)
    folder = TEST_FOLDER.fullmatch(parts[2]) if parts is not None and len(parts) == 3 else None
    story = config.stash[RUN].stories.get(int(folder.group(1))) if folder else None
    if isinstance(story, Story) and story.status == "verified" and not story.criteria:
        return True
    return None


def pytest_bdd_apply_tag(tag: str, function: Callable[..., Any]) -> bool | None:
    """Keep the criterion that a scenario is tagged with. Other tags stay with pytest-bdd."""
    if CRITERION_TAG.fullmatch(f"@{tag}"):
        CRITERIA[function] = tag
        return True
    if tag.startswith("US-"):
        return True  # The tag of the feature. The folder of the test says which story it is.
    return None


def pytest_collection_modifyitems(session: pytest.Session, config: pytest.Config, items: list[pytest.Item]) -> None:
    """Find the story of each acceptance test, and make the tests of a locked story expected failures."""
    run = config.stash[RUN]
    for item in items:
        parts = acceptance_path(item.path, config.rootpath)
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


def pytest_bdd_before_scenario(request: pytest.FixtureRequest, scenario: Scenario) -> None:
    """Fail a scenario with a sentence that no step definition reads, or that several read (STORY-11, STORY-25).

    pytest-bdd looks for a step definition when it reaches the step. A locked scenario stops at its
    first failed check, so a sentence after it that nothing reads would stay unseen.
    """
    if ITEM not in request.node.stash:
        return
    problems = []
    for step in scenario.steps:
        readers = list(find_fixturedefs_for_step(step, request._fixturemanager, request.node))
        if not readers:
            problems.append(f"No step definition reads this sentence (STORY-11): {step.keyword} {step.name}")
        elif len(readers) > 1:
            problems.append(
                f"{len(readers)} step definitions read this sentence (STORY-25): {step.keyword} {step.name}"
            )
    if problems:
        pytest.fail("\n".join(problems), pytrace=False)


@pytest.hookimpl(trylast=True)
def pytest_bdd_step_error(request: pytest.FixtureRequest, step: Step, exception: Exception) -> None:
    """Refuse a check in a `Given` or a `When` step: a locked scenario would count it as the failure it waits for."""
    if ITEM in request.node.stash and step.type != "then" and isinstance(exception, AssertionError):
        raise SetupError(f"Only a Then step asserts (STORY-25), and this one did: {step.keyword} {step.name}")


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[None]) -> Iterator[None]:
    """Fail an acceptance test that gave itself up, and keep the outcome of each one for the summary.

    pytest reports as "skipped" a test that skips, one that calls `pytest.xfail()`, and one that fails
    as its `xfail` marker expects. Only the last is accepted, and only for what a locked story waits
    for: a check that fails while the scenario runs.
    """
    report = yield
    acceptance = item.stash.get(ITEM, None)
    if acceptance is None:
        return report
    waited_for = (
        acceptance.story is not None
        and acceptance.story.status == "tests_locked"
        and call.when == "call"
        and call.excinfo is not None
        and call.excinfo.errisinstance(AssertionError)
    )
    if report.skipped and not waited_for:
        reason = call.excinfo.exconly() if call.excinfo is not None else report.longrepr
        report.outcome = "failed"
        report.longrepr = (
            "An acceptance test never skips, and never expects its own failure (STORY-12, STORY-16). "
            f"This one did: {reason}"
        )
        if hasattr(report, "wasxfail"):
            del report.wasxfail
    outcomes = item.config.stash[RUN].outcomes
    before = outcomes.get(item.nodeid)
    if report.failed:
        outcomes[item.nodeid] = "failed"
    elif report.skipped and before != "failed":
        outcomes[item.nodeid] = "xfailed"
    elif report.when == "call" and report.passed and before is None:
        outcomes[item.nodeid] = "passed"
    return report


def criterion_state(story: Story, criterion: str, run: Run) -> tuple[str, bool]:
    """Say whether a criterion is met in this run, and whether that is as it should be."""
    names = [node for node, test in run.tests.items() if test.story == story and test.criterion == criterion]
    if not names:
        return "not checked", False
    expected = "xfailed" if story.status == "tests_locked" else "passed"
    wrong = sum(run.outcomes.get(name, "not run") != expected for name in names)
    if not wrong:
        return ("waits for its code" if story.status == "tests_locked" else "met"), True
    rows = f" on {wrong} of its {len(names)} examples" if len(names) > 1 else ""
    if story.status == "tests_locked":
        return f"did not fail as expected{rows}", False
    return f"NOT MET{rows}", False


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """Fail the run when a test folder breaks its rules and, in CI, when a criterion was not checked."""
    run = session.config.stash.get(RUN, None)
    if run is None:
        return
    checked = {(test.story.id, test.criterion) for test in run.tests.values() if test.story}
    for story in run.stories.values():
        if isinstance(story, str):
            run.unreadable.append(story)
        elif story.status in ("tests_locked", "verified"):
            run.unchecked += [
                f"{story.id}: the scenario of {criterion} is not in this run (STORY-11)."
                for criterion in story.criteria
                if (story.id, criterion) not in checked
            ]
    root = session.config.rootpath
    for folder in sorted(root.joinpath(*ACCEPTANCE).glob("us_*")):
        if folder.is_dir():
            run.problems += folder_problems(root, folder)
    # Whatever ended a test, a criterion that is not as it should be never leaves the run green.
    wrong = not session.config.option.collectonly and any(
        not criterion_state(test.story, test.criterion, run)[1]
        for test in run.tests.values()
        if test.story is not None and test.criterion is not None
    )
    left_out = in_ci() and (run.unreadable or run.unchecked)
    if (run.problems or wrong or left_out) and session.exitstatus == pytest.ExitCode.OK:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


def pytest_terminal_summary(terminalreporter: Any, exitstatus: int, config: pytest.Config) -> None:
    """Say, for each story that has tests in the run, which of its criteria are met."""
    run = config.stash.get(RUN, None)
    if run is None or not (run.tests or run.problems or run.unreadable or run.unchecked):
        return
    terminalreporter.section("acceptance criteria")
    stories = {test.story.id: test.story for test in run.tests.values() if test.story is not None}
    for story in sorted(stories.values(), key=lambda story: int(story.id.split("-")[1])):
        if story.status not in ("tests_locked", "verified"):
            terminalreporter.write_line(f"{story.id} ({story.status}): its tests cannot run.", red=True)
            continue
        states = [(criterion, *criterion_state(story, criterion, run)) for criterion in story.criteria]
        good = all(ok for _, _, ok in states)
        line = ", ".join(f"{criterion} {state}" for criterion, state, _ in states) or "no live criterion"
        terminalreporter.write_line(f"{story.id} ({story.status}): {line}.", green=good, red=not good)
    unclassified = sum(test.story is None for test in run.tests.values())
    if unclassified:
        terminalreporter.write_line(f"{unclassified} acceptance tests have no story that can run them.", red=True)
    for problem in [*run.problems, *run.unreadable]:
        terminalreporter.write_line(problem, red=True)
    if in_ci():
        for criterion in run.unchecked:
            terminalreporter.write_line(criterion, red=True)
    elif run.unchecked:
        terminalreporter.write_line(f"This run leaves out {len(run.unchecked)} criteria. CI checks them all.")
