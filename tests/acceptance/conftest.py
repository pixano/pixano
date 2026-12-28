# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The fixtures of the acceptance tests, their step library, and the hooks that run them as their story says.

A step definition reaches Pixano only the way a client does (STORY-14): it asks for these fixtures,
and imports nothing from Pixano. The rules are in specs/stories/README.md.
"""

from collections.abc import Callable, Iterable, Iterator, Mapping
from pathlib import Path
from subprocess import CompletedProcess
from typing import Any

import httpx
import pytest

from tests.acceptance.helpers import Server, checked, import_dataset, run_pixano, serving, write_image_source
from tests.acceptance.plugin import (  # noqa: F401 (the hooks of this directory)
    pytest_bdd_apply_tag,
    pytest_bdd_before_scenario,
    pytest_bdd_step_error,
    pytest_collection_modifyitems,
    pytest_configure,
    pytest_ignore_collect,
    pytest_runtest_makereport,
    pytest_runtest_setup,
    pytest_sessionfinish,
    pytest_terminal_summary,
)


# The step library. pytest-bdd finds the step definitions of a module once it is imported here, as in
# `from tests.acceptance.steps.<subject> import *  # noqa: E402, F403`. This line comes before them: a
# check that fails in a step then says what it compared, as in a test module.
pytest.register_assert_rewrite("tests.acceptance.steps")

from tests.acceptance.steps.annotations import *  # noqa: E402, F403
from tests.acceptance.steps.imports import *  # noqa: E402, F403
from tests.acceptance.steps.library import *  # noqa: E402, F403
from tests.acceptance.steps.server import *  # noqa: E402, F403


@pytest.fixture
def pixano(tmp_path: Path) -> Callable[..., CompletedProcess[str]]:
    """Run the `pixano` command line, as a user would.

    `pixano("data", "formats")` runs `pixano data formats` in a temporary directory, and returns its
    `returncode`, its `stdout` and its `stderr`. The keyword `stdin` gives what the user types.
    """

    def run(*arguments: str, stdin: str | None = None) -> CompletedProcess[str]:
        return run_pixano(*arguments, cwd=tmp_path, stdin=stdin)

    return run


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    """A new Pixano data directory, made with `pixano init`. Its library holds no dataset."""
    directory = tmp_path / "data"
    checked(run_pixano("init", str(directory), cwd=tmp_path), "pixano init")
    return directory


@pytest.fixture
def server(data_dir: Path) -> Iterator[Server]:
    """Pixano, started on `data_dir` with `pixano server run`, with no inference and no job queue.

    It runs in a process of its own, which a step can stop and start again. None is left after the test.
    """
    with serving(data_dir) as server:
        yield server


@pytest.fixture
def api(server: Server) -> httpx.Client:
    """An HTTP client of the server, which reaches it after a restart too."""
    return server.client


@pytest.fixture
def image_dataset(tmp_path: Path, data_dir: Path) -> Callable[..., str]:
    """Import an image dataset into `data_dir` with `pixano data import`, and return its id.

    `image_dataset("pets", [{"id": "cat-1"}, {"id": "dog-1", "entities": [...]}])` writes one image
    per record and imports them. A record is a line of the Pixano JSONL format without its `views`
    (see `write_image_source` in helpers.py). The keyword `schema` replaces the default schema:
    entities with a `category`, and boxes in fractions of the image.
    """
    sources = tmp_path / "sources"

    def make(name: str, records: Iterable[Mapping[str, Any]], *, schema: Mapping[str, Any] | None = None) -> str:
        source = write_image_source(sources / name, name, records, schema=schema)
        return import_dataset(data_dir, source, cwd=tmp_path)

    return make


@pytest.fixture
def folders(tmp_path: Path) -> Path:
    """Where the user keeps their folders of images, each under its name. It does not exist yet."""
    return tmp_path / "folders"


@pytest.fixture
def earlier_jobs() -> list[str]:
    """The ids of the import jobs that the `Given` steps ran to their end, before what the user does."""
    return []


@pytest.fixture
def earlier_ids() -> dict[str, str | None]:
    """The ID that each dataset had when the scenario made it, empty or by an import, by its name. None without one."""
    return {}
