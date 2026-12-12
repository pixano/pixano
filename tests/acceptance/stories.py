# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Read the user stories of specs/stories/: their status and their acceptance criteria.

The story rules are in specs/stories/README.md. This module reads only what the acceptance tests
need to run, and refuses what would change how they run. It is not the verifier of those rules,
which checks the rest of a story: its whole header, its replaced criteria, the rules it cites.
"""

import ast
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from gherkin.errors import ParserError
from gherkin.parser import Parser


STORIES = Path("specs") / "stories"
STATUSES = ("ready", "tests_locked", "verified", "dropped")
# The name of a story file (STORY-2), and of the folder of its acceptance tests.
STORY_FILE = re.compile(r"US-([1-9][0-9]*)-[a-z0-9]+(?:-[a-z0-9]+)*\.feature")
TEST_FOLDER = re.compile(r"us_([1-9][0-9]*)")
# One line of the header of a story, a comment above its feature: `# status: ready`.
HEADER = re.compile(r"#\s*([a-z_]+)\s*:\s*(.*)")
CRITERION_TAG = re.compile(r"@(AC-[1-9][0-9]*)")


class StoryError(Exception):
    """A story file that the acceptance tests cannot read."""


@dataclass(frozen=True)
class Story:
    """One user story, as its acceptance tests need it.

    Attributes:
        id: `US-<n>`.
        path: The story file, relative to the root of the repository.
        status: One of STATUSES.
        criteria: The live criteria, in the order of the file. A replaced criterion has no scenario
            any more (STORY-8), so it is not one of them.
    """

    id: str
    path: Path
    status: str
    criteria: tuple[str, ...]


def read_story(root: Path, path: Path) -> Story:
    """Read one story file.

    Args:
        root: The root of the repository.
        path: The story file, relative to `root`. Its name is the name of a story file.

    Returns:
        The story.

    Raises:
        StoryError: The file is not valid Gherkin, has no known status, or has a tag or a scenario
            that STORY-23 refuses.
    """
    name = STORY_FILE.fullmatch(path.name)
    if name is None:
        raise StoryError("it is not named like a story file, US-<n>-<slug>.feature (STORY-2)")
    story_id = f"US-{name.group(1)}"
    try:
        document = Parser().parse((root / path).read_text(encoding="utf-8"))
    except ParserError as error:
        raise StoryError(f"it is not valid Gherkin (STORY-3): {error}") from error
    feature = document.get("feature")
    if feature is None:
        raise StoryError("it has no feature (STORY-3)")
    if feature["language"] != "en":
        raise StoryError("its keywords are not the English ones of Gherkin (STORY-3)")
    first_line = min(line["location"]["line"] for line in (feature, *feature["tags"]))
    header = [HEADER.fullmatch(comment["text"].strip()) for comment in comments_above(document, first_line)]
    statuses = [line.group(2) for line in header if line is not None and line.group(1) == "status"]
    if len(statuses) != 1 or statuses[0] not in STATUSES:
        raise StoryError(
            f"its header has the status {', '.join(statuses) or 'none'}, and needs one of {', '.join(STATUSES)}"
        )
    if tags_of(feature) != [f"@{story_id}"]:
        raise StoryError(f"its feature carries {spoken(tags_of(feature))}, and needs one tag, @{story_id} (STORY-23)")
    return Story(id=story_id, path=path, status=statuses[0], criteria=criteria_of(feature))


def comments_above(document: Any, line: int) -> Iterator[Any]:
    """List the comments of a Gherkin document that come before a line."""
    return (comment for comment in document["comments"] if comment["location"]["line"] < line)


def tags_of(node: Any) -> list[str]:
    """List the tags of a feature, a rule, a scenario or a table of examples, as they are written."""
    return [tag["name"] for tag in node["tags"]]


def spoken(tags: list[str]) -> str:
    """Name some tags in a message."""
    return " and ".join(tags) or "no tag"


def criteria_of(feature: Any) -> tuple[str, ...]:
    """List the criteria of a feature: one scenario each, with its ID as its only tag (STORY-23)."""
    criteria: list[str] = []
    names: set[str] = set()
    for scenario in scenarios_of(feature):
        tags = tags_of(scenario)
        tag = CRITERION_TAG.fullmatch(tags[0]) if len(tags) == 1 else None
        if tag is None:
            raise StoryError(
                f"its scenario {scenario['name']!r} carries {spoken(tags)}, and needs one tag, @AC-<n> (STORY-23)"
            )
        if tag.group(1) in criteria:
            raise StoryError(f"it has {tag.group(1)} twice (STORY-23)")
        # pytest-bdd finds a scenario by its name: of two with one name, it would run only the last.
        if scenario["name"] in names:
            raise StoryError(f"two of its scenarios are named {scenario['name']!r}, so one of them would not run")
        for examples in scenario["examples"]:
            refuse_tags(examples, "a table of examples")
        criteria.append(tag.group(1))
        names.add(scenario["name"])
    return tuple(criteria)


def scenarios_of(feature: Any) -> Iterator[Any]:
    """List the scenarios of a feature, those inside a rule included."""
    for child in feature["children"]:
        if "scenario" in child:
            yield child["scenario"]
        elif "rule" in child:
            refuse_tags(child["rule"], "a rule")
            yield from scenarios_of(child["rule"])


def refuse_tags(node: Any, what: str) -> None:
    """Refuse a tag where a story has none: it could skip a scenario, or change how it runs."""
    if node["tags"]:
        raise StoryError(f"{what} carries {spoken(tags_of(node))}, and only a criterion has a tag (STORY-23)")


def story_files(root: Path) -> dict[int, list[Path]]:
    """List the story files by number, relative to the root of the repository."""
    found: dict[int, list[Path]] = {}
    directory = root / STORIES
    if not directory.is_dir():
        return found
    for path in sorted(directory.iterdir()):
        match = STORY_FILE.fullmatch(path.name)
        if match and path.is_file():
            found.setdefault(int(match.group(1)), []).append(STORIES / path.name)
    return found


def folder_problems(root: Path, folder: Path) -> list[str]:
    """Say what a test folder holds besides the module that binds the scenarios of its story (STORY-14).

    Args:
        root: The root of the repository.
        folder: The test folder, tests/acceptance/us_<n>/.

    Returns:
        One message per file that should not be there, or that does more than it should.
    """
    binding = f"test_{folder.name}.py"
    problems = []
    for path in sorted(folder.rglob("*")):
        inside = path.relative_to(folder)
        if path.is_dir() or "__pycache__" in inside.parts or path.name.startswith("."):
            continue
        shown = path.relative_to(root).as_posix()
        if inside.as_posix() == "__init__.py":
            if statements(path):
                problems.append(f"{shown}: the __init__.py of a test folder holds no code (STORY-14).")
        elif inside.as_posix() != binding:
            problems.append(f"{shown}: a test folder holds only {binding} and __init__.py (STORY-14).")
        elif not binds_its_story(root, path, folder.name.removeprefix("us_")):
            problems.append(
                f"{shown}: this module does one thing, it binds the scenarios of its story, as "
                f'scenarios("../../../specs/stories/US-{folder.name.removeprefix("us_")}-<slug>.feature"). '
                "A step definition goes to tests/acceptance/steps/ (STORY-14, STORY-25)."
            )
    return problems


def statements(path: Path) -> list[ast.stmt]:
    """List the statements of a module, without its docstring. A module that does not parse has none."""
    try:
        body = ast.parse(path.read_text(encoding="utf-8")).body
    except SyntaxError:
        return []
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
        return body[1:]
    return body


def binds_its_story(root: Path, module: Path, number: str) -> bool:
    """Tell whether a module only imports `scenarios` and calls it on the story file of its folder."""
    match statements(module):
        case [
            ast.ImportFrom(module="pytest_bdd", names=[ast.alias(name="scenarios", asname=None)]),
            ast.Expr(ast.Call(func=ast.Name(id="scenarios"), args=[ast.Constant(value=str(target))], keywords=[])),
        ]:
            story = (module.parent / target).resolve()
            name = STORY_FILE.fullmatch(story.name)
            return story.parent == (root / STORIES).resolve() and name is not None and name.group(1) == number
    return False
