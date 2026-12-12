# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Check that a pull request which changes a specification changes nothing else and carries the spec label.

The specifications in specs/ are the source of truth on how Pixano is built. A change to them is
agreed on its own, so it travels in its own pull request: never next to the code it allows.

A user story is the one exception (SPEC-8, SPEC-9). The status of a story follows its tests and its
code, so a story file changes in their pull requests, as the story rules say (specs/stories/README.md).
Every other path under specs/ is protected, a new one included: only a path named exactly like a
story file leaves the rule.

The Specs workflow runs this in a checkout of the merge commit of the pull request.
"""

import json
import os
import re
import subprocess
import sys


SPECS = "specs"
STORIES = "specs/stories"
LABEL = "spec-change"
# The name of a story file, as STORY-2 gives it. A name that almost matches is no story file.
STORY = re.compile(r"specs/stories/US-[1-9][0-9]*-[a-z0-9]+(-[a-z0-9]+)*\.feature")
# The two files of specs/stories/ that are not stories: the story rules and their template.
STORY_RULES = ("specs/stories/README.md", "specs/stories/_TEMPLATE.feature")
# How many paths a message names before it says "and N more".
SHOWN = 10


def in_specs(path: str) -> bool:
    """Tell whether a path is the top-level specs directory or inside it."""
    return path.split("/", 1)[0] == SPECS


def is_story(path: str) -> bool:
    """Tell whether a path is a story file: specs/stories/US-<n>-<slug>.feature, and nothing else."""
    return STORY.fullmatch(path) is not None


def is_spec(path: str) -> bool:
    """Tell whether a path is protected: under specs/, and not a story file."""
    return in_specs(path) and not is_story(path)


def almost_a_story(path: str) -> bool:
    """Tell whether a protected path sits where the stories are, without being one of their rules."""
    return path.startswith(STORIES + "/") and is_spec(path) and path not in STORY_RULES


def listing(paths: list[str]) -> str:
    """Quote paths on one line, so that a file name cannot start a workflow command."""
    more = f" and {len(paths) - SHOWN} more" if len(paths) > SHOWN else ""
    return ", ".join(json.dumps(path) for path in paths[:SHOWN]) + more


def violations(paths: list[str], labels: list[str]) -> list[str]:
    """List what a pull request gets wrong about the specifications.

    Args:
        paths: Every path the pull request changes on its base branch. A renamed file counts
            twice, under its old path and under its new one.
        labels: The labels the pull request carries.

    Returns:
        One message per broken rule, each saying what to do. Empty when the pull request complies.
        When a rule is broken, one more message names the paths that look like stories and are not.
    """
    inside = sorted(path for path in paths if is_spec(path))
    stories = sorted(path for path in paths if is_story(path))
    outside = sorted(path for path in paths if not in_specs(path))
    lookalikes = [path for path in outside if path.split("/", 1)[0].lower() == SPECS]
    messages = []
    if lookalikes:
        messages.append(
            f"The specifications directory is spelled {SPECS}/, in lower case. These paths are not in it, so its "
            f"code owner would not be asked to review them: {listing(lookalikes)}. Rename the directory to {SPECS}/."
        )
    if inside and outside:
        messages.append(
            f"This pull request changes {SPECS}/ and files outside {SPECS}/. A change to a specification is its own "
            f"pull request: move one of the two groups to a separate pull request. Under {SPECS}/: {listing(inside)}. "
            f"Outside {SPECS}/: {listing(outside)}."
        )
    if inside and stories:
        messages.append(
            "This pull request changes specifications and user stories. A pull request that changes a specification "
            "changes no story file (SPEC-8): move one of the two groups to a separate pull request. Specifications: "
            f"{listing(inside)}. Stories: {listing(stories)}."
        )
    if inside and LABEL not in labels:
        messages.append(
            f'This pull request changes {SPECS}/ but does not carry the label "{LABEL}". Add the label, or ask a '
            "maintainer to add it: this check then runs again by itself."
        )
    near_misses = [path for path in inside if almost_a_story(path)]
    if messages and near_misses:
        messages.append(
            f"These paths are in {STORIES}/ but are not named like a story file, US-<n>-<slug>.feature (STORY-2), so "
            f"they count as specifications: {listing(near_misses)}. If one is meant to be a story, rename it."
        )
    return messages


def output(*command: str) -> str:
    """Return what a command prints. A command that fails raises, and the check fails with it."""
    return subprocess.run(
        command, check=True, stdout=subprocess.PIPE, encoding="utf-8", errors="backslashreplace"
    ).stdout


def changed_paths() -> list[str] | None:
    """List the paths that merging the pull request would change on its base branch.

    The checkout is the merge commit of the pull request: its first parent is the base branch.
    Rename detection is off, so a file moved across the border of specs/ shows on both sides.

    Returns:
        The paths, or None when the checkout is not a merge commit.
    """
    parents = output("git", "rev-list", "--parents", "-n", "1", "HEAD").split()[1:]
    if len(parents) != 2:
        return None
    diff = output("git", "diff", "--no-renames", "--name-only", "-z", "HEAD^1", "HEAD")
    return [path for path in diff.split("\0") if path]


def main() -> int:
    """Check the pull request whose merge commit is checked out, and return the exit code."""
    event = os.environ.get("GITHUB_EVENT_NAME")
    if event == "push":
        print("A push, not a pull request: nothing to check.")
        return 0
    if event != "pull_request":
        print(f"::error title=Specs::This check knows pull requests and pushes, not the event {json.dumps(event)}.")
        return 1

    paths = changed_paths()
    if paths is None:
        print(
            "::error title=Specs::This check reads the merge commit of the pull request, and the commit checked "
            "out is not a merge. Re-run this job."
        )
        return 1

    labels: list[str] = []
    if any(is_spec(path) for path in paths):
        # Read now, not taken from the event: a re-run after a label change must see the new labels.
        repository, number = os.environ["GITHUB_REPOSITORY"], os.environ["PR_NUMBER"]
        pull = json.loads(output("gh", "api", f"repos/{repository}/pulls/{number}"))
        labels = [label["name"] for label in pull["labels"]]

    messages = violations(paths, labels)
    for message in messages:
        print(f"::error title=Specs::{message}")
    if not messages:
        print(
            f"Of {len(paths)} changed files, {sum(map(is_spec, paths))} are specifications and "
            f"{sum(map(is_story, paths))} are story files: nothing to report."
        )
    return 1 if messages else 0


if __name__ == "__main__":
    sys.exit(main())
