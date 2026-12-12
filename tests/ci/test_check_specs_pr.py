# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Tests of the Specs check, .github/scripts/check_specs_pr.py."""

import importlib.util
import json
import os
import subprocess
from pathlib import Path

import pytest


SCRIPT = Path(__file__).parents[2] / ".github" / "scripts" / "check_specs_pr.py"
_module_spec = importlib.util.spec_from_file_location("check_specs_pr", SCRIPT)
check_specs_pr = importlib.util.module_from_spec(_module_spec)
_module_spec.loader.exec_module(check_specs_pr)

LABELLED = ["spec-change"]
STORY = "US-1-import-a-dataset.feature"


@pytest.mark.parametrize(
    ("paths", "labels", "fragments"),
    [
        # Nothing under specs/: the label does not matter.
        ([], [], []),
        (["src/a.py"], [], []),
        (["src/a.py"], LABELLED, []),
        # Only the top-level directory is the specifications.
        (["docs/specs/b.md", "specs.md", "src/specs/c.py"], [], []),
        # A spec pull request.
        (["specs/a.md", "specs/sub/b.md"], LABELLED, []),
        (["specs/a.md"], [], ["does not carry"]),
        (["specs/a.md"], ["Spec-Change"], ["does not carry"]),
        # A spec changed next to something else, with or without the label.
        (["specs/a.md", "README.md"], LABELLED, ["files outside"]),
        (["specs/a.md", "README.md"], [], ["files outside", "does not carry"]),
        # A file moved out of specs/, as a diff without rename detection lists it.
        (["specs/a.md", "docs/a.md"], LABELLED, ["files outside"]),
        # A spec deleted, and specs/ replaced by a file.
        (["specs/a.md"], LABELLED, []),
        (["specs"], [], ["does not carry"]),
        # A directory that only looks like specs/ escapes its code owner.
        (["Specs/a.md"], LABELLED, ["lower case"]),
        # A story file is not a specification: it changes without the label, next to tests and code.
        (["specs/stories/US-1-import-a-dataset.feature"], [], []),
        (["specs/stories/US-1-import-a-dataset.feature"], LABELLED, []),
        (["specs/stories/US-12-a.feature", "tests/acceptance/us_12/test_a.py", "src/pixano/api/a.py"], [], []),
        # A specification never changes next to a story, with or without the label.
        (["specs/stories/US-1-a.feature", "specs/stories/README.md"], LABELLED, ["no story file"]),
        (["specs/stories/US-1-a.feature", "specs/architecture/jobs.md"], [], ["no story file", "does not carry"]),
        (["specs/a.md", "README.md", "specs/stories/US-1-a.feature"], LABELLED, ["files outside", "no story file"]),
        # The story rules and their template are specifications.
        (["specs/stories/README.md", "specs/stories/_TEMPLATE.feature"], LABELLED, []),
        (["specs/stories/README.md"], [], ["does not carry"]),
        (["specs/stories/_TEMPLATE.feature", "src/a.py"], LABELLED, ["files outside"]),
        # A name that is almost a story name is a specification. When that breaks a rule, the last message says so.
        (["specs/stories/US-01-a.feature"], LABELLED, []),
        (["specs/stories/US-01-a.feature"], [], ["does not carry", "not named like a story file"]),
        (["specs/stories/US-1-a.txt", "src/a.py"], LABELLED, ["files outside", "not named like a story file"]),
        # A story written in Markdown, the format that stories had before Gherkin.
        (["specs/stories/US-1-a.md", "src/a.py"], LABELLED, ["files outside", "not named like a story file"]),
        (
            ["specs/stories/US-1-A.feature", "specs/stories/US-2-b.feature"],
            LABELLED,
            ["no story file", "not named like a story"],
        ),
    ],
)
def test_violations(paths, labels, fragments):
    messages = check_specs_pr.violations(paths, labels)
    assert len(messages) == len(fragments)
    assert all(fragment in message for fragment, message in zip(fragments, messages))


@pytest.mark.parametrize(
    "path",
    [
        "specs/stories/US-1-a.feature",
        "specs/stories/US-10-import-a-dataset.feature",
        "specs/stories/US-7-export-to-coco-2.feature",
    ],
)
def test_a_story_file_is_not_protected(path):
    assert check_specs_pr.is_story(path)
    assert not check_specs_pr.is_spec(path)


@pytest.mark.parametrize(
    "path",
    [
        # The number: none, a leading zero, zero, a digit that is not ASCII.
        "specs/stories/US-a.feature",
        "specs/stories/US-01-a.feature",
        "specs/stories/US-0-a.feature",
        "specs/stories/US-\u0661-a.feature",
        # The slug: none, upper case, an underscore, a hyphen that joins nothing, a letter that is not ASCII.
        "specs/stories/US-1.feature",
        "specs/stories/US-1-.feature",
        "specs/stories/US-1-A.feature",
        "specs/stories/US-1-a_b.feature",
        "specs/stories/US-1-a--b.feature",
        "specs/stories/US-1--a.feature",
        "specs/stories/US-1-a-.feature",
        "specs/stories/US-1-\u00e9.feature",
        # The prefix, the extension, and what follows the name.
        "specs/stories/us-1-a.md",
        "specs/stories/US-1-a.FEATURE",
        "specs/stories/US-1-a.md",
        "specs/stories/US-1-a.feature.md",
        "specs/stories/US-1-a.feature.txt",
        "specs/stories/US-1-a.feature\n",
        "specs/stories/US-1-a.feature/b.md",
        # The folder: deeper, elsewhere in specs/, in another case, not written plainly.
        "specs/stories/drafts/US-1-a.feature",
        "specs/US-1-a.feature",
        "specs/architecture/US-1-a.feature",
        "specs/Stories/US-1-a.feature",
        "specs/stories/../stories/US-1-a.feature",
        "specs//stories/US-1-a.feature",
        # What the folder holds besides stories, and the folder itself.
        "specs/stories/README.md",
        "specs/stories/_TEMPLATE.feature",
        "specs/stories",
    ],
)
def test_a_name_that_is_almost_a_story_name_stays_protected(path):
    assert not check_specs_pr.is_story(path)
    assert check_specs_pr.is_spec(path)


def test_a_story_outside_specs_is_neither_a_story_nor_a_specification():
    path = "docs/specs/stories/US-1-a.feature"
    assert not check_specs_pr.is_story(path)
    assert not check_specs_pr.is_spec(path)


def test_a_message_names_the_paths_on_both_sides():
    (message,) = check_specs_pr.violations(["specs/jobs.md", "src/pixano/api/jobs.py"], LABELLED)
    assert '"specs/jobs.md"' in message
    assert '"src/pixano/api/jobs.py"' in message


def test_a_long_list_of_paths_is_cut():
    paths = ["specs/a.md"] + [f"src/{index:02}.py" for index in range(25)]
    (message,) = check_specs_pr.violations(paths, LABELLED)
    assert '"src/09.py"' in message
    assert '"src/10.py"' not in message
    assert "and 15 more" in message


def test_a_file_name_cannot_start_a_workflow_command():
    (message,) = check_specs_pr.violations(["specs/a\n::notice::b.md", "c"], LABELLED)
    assert "\n" not in message


def _git(repository: Path, *arguments: str) -> None:
    """Run git in a repository, away from the configuration of the machine."""
    subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false", *arguments],
        cwd=repository,
        check=True,
        capture_output=True,
        env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"},
    )


def _commit(repository: Path, message: str) -> None:
    _git(repository, "add", "--all")
    _git(repository, "commit", "--message", message)


@pytest.fixture
def repository(tmp_path, monkeypatch):
    """A repository with one spec, one story and one source file on main, and the tests running inside it."""
    repository = tmp_path / "repository"
    (repository / "specs" / "stories").mkdir(parents=True)
    (repository / "specs" / "jobs.md").write_text("# Jobs\n\nA job runs in the worker.\n" * 10)
    (repository / "specs" / "stories" / STORY).write_text(
        "# status: ready\n# card: PM-1\n@US-1\nFeature: Import a dataset\n" + "\n  # A line.\n" * 10
    )
    (repository / "src.py").write_text("print('pixano')\n")
    _git(repository, "init", "--initial-branch=main")
    _commit(repository, "base")
    monkeypatch.chdir(repository)
    return repository


def _merge_a_pull_request(repository: Path, change) -> None:
    """Leave the repository on the merge commit of a pull request, as the Specs workflow finds it.

    The base branch moves on while the pull request is open: what it brings is not what the pull
    request changes.
    """
    _git(repository, "switch", "--create", "pull-request")
    change(repository)
    _commit(repository, "the pull request")
    _git(repository, "switch", "main")
    (repository / "meanwhile.py").write_text("print('main moved on')\n")
    _commit(repository, "main moves on")
    _git(repository, "merge", "--no-ff", "--message", "merge", "pull-request")


def _move_the_spec_out(repository: Path) -> None:
    (repository / "docs").mkdir()
    _git(repository, "mv", "specs/jobs.md", "docs/jobs.md")


def _edit_the_spec(repository: Path) -> None:
    (repository / "specs" / "jobs.md").write_text("# Jobs\n\nA job runs in the worker, never in the API.\n")


def _edit_the_code(repository: Path) -> None:
    (repository / "src.py").write_text("print('pixano 2')\n")


def _lock_the_tests_of_the_story(repository: Path) -> None:
    """What a tests PR does: it adds the acceptance tests of the story, and changes its status."""
    story = repository / "specs" / "stories" / STORY
    story.write_text(story.read_text().replace("status: ready", "status: tests_locked"))
    tests = repository / "tests" / "acceptance" / "us_1"
    tests.mkdir(parents=True)
    (tests / "test_import.py").write_text("def test_import():\n    assert False\n")


def _edit_the_spec_and_the_story(repository: Path) -> None:
    _edit_the_spec(repository)
    story = repository / "specs" / "stories" / STORY
    story.write_text(story.read_text().replace("status: ready", "status: tests_locked"))


def _rename_the_story_and_edit_the_code(repository: Path) -> None:
    _git(repository, "mv", f"specs/stories/{STORY}", "specs/stories/US-1-Import.feature")
    _edit_the_code(repository)


def test_changed_paths_lists_what_the_pull_request_changes(repository):
    _merge_a_pull_request(repository, _edit_the_code)
    assert check_specs_pr.changed_paths() == ["src.py"]


def test_changed_paths_lists_a_moved_file_on_both_sides(repository):
    _merge_a_pull_request(repository, _move_the_spec_out)
    assert check_specs_pr.changed_paths() == ["docs/jobs.md", "specs/jobs.md"]


def test_changed_paths_refuses_a_commit_that_is_not_a_merge(repository):
    assert check_specs_pr.changed_paths() is None


@pytest.fixture
def pull_request_event(monkeypatch):
    """The environment of the Specs job on a pull request, with the labels GitHub would answer."""
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    monkeypatch.setenv("GITHUB_REPOSITORY", "pixano/pixano")
    monkeypatch.setenv("PR_NUMBER", "1")
    answered = {"labels": [], "calls": 0}
    run = check_specs_pr.output

    def output(*command: str) -> str:
        if command[0] != "gh":
            return run(*command)
        assert command == ("gh", "api", "repos/pixano/pixano/pulls/1")
        answered["calls"] += 1
        return json.dumps({"labels": [{"name": name} for name in answered["labels"]]})

    monkeypatch.setattr(check_specs_pr, "output", output)
    return answered


def test_a_code_pull_request_passes_without_asking_for_its_labels(repository, pull_request_event, capsys):
    _merge_a_pull_request(repository, _edit_the_code)
    assert check_specs_pr.main() == 0
    assert pull_request_event["calls"] == 0
    assert "::error" not in capsys.readouterr().out


def test_a_spec_pull_request_fails_without_the_label_and_passes_with_it(repository, pull_request_event, capsys):
    _merge_a_pull_request(repository, _edit_the_spec)

    assert check_specs_pr.main() == 1
    assert "::error title=Specs::" in capsys.readouterr().out

    pull_request_event["labels"] = ["spec-change"]
    assert check_specs_pr.main() == 0
    assert "::error" not in capsys.readouterr().out


def test_a_spec_moved_out_of_specs_fails_even_with_the_label(repository, pull_request_event, capsys):
    pull_request_event["labels"] = ["spec-change"]
    _merge_a_pull_request(repository, _move_the_spec_out)
    assert check_specs_pr.main() == 1
    assert "files outside" in capsys.readouterr().out


def test_a_story_changes_with_its_tests_without_the_label(repository, pull_request_event, capsys):
    _merge_a_pull_request(repository, _lock_the_tests_of_the_story)
    assert check_specs_pr.changed_paths() == [f"specs/stories/{STORY}", "tests/acceptance/us_1/test_import.py"]
    assert check_specs_pr.main() == 0
    assert pull_request_event["calls"] == 0
    out = capsys.readouterr().out
    assert "::error" not in out
    assert "1 are story files" in out


def test_a_story_changed_next_to_a_spec_fails_even_with_the_label(repository, pull_request_event, capsys):
    pull_request_event["labels"] = ["spec-change"]
    _merge_a_pull_request(repository, _edit_the_spec_and_the_story)
    assert check_specs_pr.main() == 1
    assert "no story file" in capsys.readouterr().out


def test_a_story_renamed_to_a_name_that_is_not_one_is_a_spec_again(repository, pull_request_event, capsys):
    pull_request_event["labels"] = ["spec-change"]
    _merge_a_pull_request(repository, _rename_the_story_and_edit_the_code)
    assert check_specs_pr.main() == 1
    out = capsys.readouterr().out
    assert "files outside" in out
    assert "not named like a story file" in out
    assert '"specs/stories/US-1-Import.feature"' in out


def test_a_commit_that_is_not_a_merge_fails(repository, pull_request_event, capsys):
    assert check_specs_pr.main() == 1
    assert "not a merge" in capsys.readouterr().out


def test_a_push_has_nothing_to_check(monkeypatch):
    monkeypatch.setenv("GITHUB_EVENT_NAME", "push")
    assert check_specs_pr.main() == 0


def test_an_unknown_event_fails(monkeypatch, capsys):
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request_target")
    assert check_specs_pr.main() == 1
    assert "::error" in capsys.readouterr().out
