# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Build what the acceptance tests start from, and reach Pixano as a client does.

These are shared helpers (STORY-14): they build data, start Pixano, and read what it answers, the way
a user would, and never check anything. When they cannot build what a test starts from, they raise SetupError, which
is not an AssertionError: a test of a locked story then fails the run instead of counting as an
expected failure.
"""

import json
import os
import shutil
import subprocess
import sysconfig
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient
from PIL import Image

from pixano.api.main import create_app
from pixano.api.settings import Settings, get_settings


# Wide enough that the command line wraps no line of what it prints.
COLUMNS = "200"
# A command that runs longer than this is stuck.
TIMEOUT_S = 600
# The import spec of an image dataset: one image per record, entities with a category, boxes.
IMAGE_SCHEMA: dict[str, Any] = {
    "entity": {"attrs": {"category": "str"}},
    "annotations": ["bbox"],
}
# The first line of the JSONL file: boxes are [x, y, width, height], in fractions of the image.
IMAGE_HEADER: dict[str, Any] = {
    "$pixano": "jsonl/2",
    "defaults": {
        "bbox": {"format": "xywh", "is_normalized": True},
        "source": {"type": "ground_truth", "name": "acceptance"},
    },
}


class SetupError(RuntimeError):
    """What a test starts from could not be built. The test checks nothing then."""


def command() -> str:
    """Find the `pixano` command of the environment that runs the tests."""
    found = shutil.which("pixano", path=sysconfig.get_path("scripts"))
    if found is None:
        raise SetupError("The pixano command is not installed in this environment. Run `uv sync`.")
    return found


def run_pixano(*arguments: str, cwd: Path, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    """Run the `pixano` command line, as a user would, and return what it did.

    Args:
        arguments: The arguments, as typed after `pixano`.
        cwd: The directory to run it in.
        stdin: What the user types, if anything.

    Returns:
        The exit code, and what the command printed on its standard output and its standard error.
    """
    environment = {**os.environ, "COLUMNS": COLUMNS, "NO_COLOR": "1", "TERM": "dumb"}
    return subprocess.run(
        [command(), *arguments],
        cwd=cwd,
        input=stdin,
        capture_output=True,
        text=True,
        env=environment,
        timeout=TIMEOUT_S,
    )


def checked(result: subprocess.CompletedProcess[str], what: str) -> subprocess.CompletedProcess[str]:
    """Return the result of a command that builds what a test starts from, or raise SetupError."""
    if result.returncode != 0:
        raise SetupError(
            f"{what} failed with the exit code {result.returncode}.\n"
            f"Standard output:\n{result.stdout}\nStandard error:\n{result.stderr}"
        )
    return result


@contextmanager
def serving(data_dir: Path) -> Iterator[httpx.Client]:
    """Serve a data directory, and give an HTTP client of the app, with no inference and no job queue.

    The app is the one that `pixano server run` serves. It starts with the block, and stops with it. An
    error in the app is answered 500, as a client sees it: it does not raise in the test.
    """
    settings = Settings(data_dir=data_dir)
    app = create_app(settings)
    app.dependency_overrides[get_settings] = lambda: settings
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client


def answered(answer: httpx.Response, what: str) -> Any:
    """Return the JSON of an answer that a test needs to go on, or raise SetupError."""
    if not answer.is_success:
        raise SetupError(f"{what} was answered {answer.status_code}: {answer.text}")
    return answer.json()


def write_image_source(
    directory: Path,
    name: str,
    records: Iterable[Mapping[str, Any]],
    *,
    schema: Mapping[str, Any] | None = None,
    split: str = "train",
) -> Path:
    """Write the source of an image dataset in the Pixano JSONL format, ready for `pixano data import`.

    Args:
        directory: Where to write the source. It must not exist.
        name: The name of the dataset.
        records: One mapping per record, as a line of the JSONL file, without its `views`: an `id`, and
            the `entities` with their `annotations`, if any. A record MAY give the `size` of its image,
            `[width, height]`, 64 by 48 pixels by default. The image is drawn here, in a colour of its own.
        schema: The schema of the import spec. By default, entities with a category, and boxes.
        split: The split of every record.

    Returns:
        The source directory.
    """
    images = directory / split / "images"
    images.mkdir(parents=True)
    lines = [IMAGE_HEADER]
    for index, record in enumerate(records):
        line = {key: value for key, value in record.items() if key != "size"}
        width, height = record.get("size", (64, 48))
        image = f"images/{line['id']}.png"
        Image.new("RGB", (width, height), ((53 * index) % 256, (97 * index) % 256, 160)).save(
            directory / split / image
        )
        lines.append({**line, "views": {"image": image}})
    (directory / split / "metadata.jsonl").write_text("".join(json.dumps(line) + "\n" for line in lines))
    spec = {
        "pixano": 2,
        "format": "pixano_jsonl",
        "dataset": {"name": name, "workspace": "image"},
        "schema": dict(schema if schema is not None else IMAGE_SCHEMA),
    }
    # JSON is YAML: the spec needs no YAML writer.
    (directory / "dataset.yaml").write_text(json.dumps(spec, indent=2) + "\n")
    return directory


def import_dataset(data_dir: Path, source: Path, *, cwd: Path) -> str:
    """Import a source with `pixano data import`, and return the id of the dataset it created.

    The import queues no job: no embeddings and no statistics.
    """
    checked(
        run_pixano(
            "data", "import", str(data_dir), str(source), "--yes", "--no-embeddings", "--no-statistics", cwd=cwd
        ),
        f"The import of {source.name}",
    )
    name = json.loads((source / "dataset.yaml").read_text())["dataset"]["name"]
    with serving(data_dir) as api:
        ids = [dataset["id"] for dataset in list_datasets(api) if dataset["name"] == name]
    if len(ids) != 1:
        raise SetupError(
            f"The import of {source.name} succeeded, but the library holds {len(ids)} datasets named {name!r}."
        )
    return ids[0]


def list_datasets(api: httpx.Client) -> list[dict[str, Any]]:
    """List the datasets of the library, as the REST API describes them (API-10)."""
    return answered(api.get("/datasets"), "The list of the datasets")
