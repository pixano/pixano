# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Read the user stories of specs/stories/: their status and their acceptance criteria.

The story rules are in specs/stories/README.md. This module reads only what the acceptance tests
need to run: it is not the verifier of those rules, which checks the stories themselves.
"""

import re
from dataclasses import dataclass, field
from pathlib import Path


STORIES = Path("specs") / "stories"
STATUSES = ("ready", "tests_locked", "verified", "dropped")
# The name of a story file (STORY-2), and of the folder of its acceptance tests.
STORY_FILE = re.compile(r"US-([1-9][0-9]*)-[a-z0-9]+(?:-[a-z0-9]+)*\.md")
TEST_FOLDER = re.compile(r"us_([1-9][0-9]*)")
# A criterion, as the template writes it: `**AC-<k>.** <what a client observes>`.
CRITERION = re.compile(r"\*\*(AC-[1-9][0-9]*)\.\*\*\s*(.*)")
CRITERION_ID = re.compile(r"AC-[1-9][0-9]*")


class StoryError(Exception):
    """A story file that the acceptance tests cannot read."""


@dataclass(frozen=True)
class Story:
    """One user story, as its acceptance tests need it.

    Attributes:
        id: `US-<n>`.
        path: The story file, relative to the root of the repository.
        status: One of STATUSES.
        live: The criteria that no later story replaced, in the order of the file.
        replaced: The criteria that a later story replaced (STORY-8).
    """

    id: str
    path: Path
    status: str
    live: tuple[str, ...]
    replaced: tuple[str, ...] = field(default=())


def frontmatter(text: str) -> dict[str, str]:
    """Read the frontmatter of a story: one `key: value` per line, between two `---` lines."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise StoryError("it does not start with a frontmatter between two lines `---`")
    values: dict[str, str] = {}
    for line in lines[1:]:
        if line.strip() == "---":
            return values
        key, separator, value = line.partition(":")
        if separator:
            values[key.strip()] = value.strip()
    raise StoryError("its frontmatter has no closing line `---`")


def read_story(root: Path, path: Path) -> Story:
    """Read one story file.

    Args:
        root: The root of the repository.
        path: The story file, relative to `root`.

    Returns:
        The story.

    Raises:
        StoryError: The file has no frontmatter, no known status, or a criterion twice.
    """
    text = (root / path).read_text(encoding="utf-8")
    values = frontmatter(text)
    status = values.get("status", "")
    if status not in STATUSES:
        raise StoryError(f"its status is {status!r}, and a status is one of {', '.join(STATUSES)}")
    live: list[str] = []
    replaced: list[str] = []
    for line in text.splitlines():
        match = CRITERION.match(line.strip())
        if not match:
            continue
        criterion, rest = match.groups()
        if criterion in live or criterion in replaced:
            raise StoryError(f"it has {criterion} twice")
        (replaced if rest.startswith("Replaced by") else live).append(criterion)
    number = STORY_FILE.fullmatch(path.name)
    return Story(
        id=f"US-{number.group(1)}" if number else path.stem,
        path=path,
        status=status,
        live=tuple(live),
        replaced=tuple(replaced),
    )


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
