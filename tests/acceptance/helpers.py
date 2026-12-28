# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Build what the acceptance tests start from, and reach Pixano as a client does.

These are shared helpers (STORY-14): they build data, start Pixano, and read what it answers, the way
a user would, and never check anything. When they cannot build what a test starts from, they raise
SetupError, which is not an AssertionError: a test of a locked story then fails the run instead of
counting as an expected failure.
"""

import hashlib
import json
import os
import random
import re
import shutil
import signal
import socket
import subprocess
import sys
import sysconfig
import time
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
from parse import with_pattern
from PIL import Image
from pytest_bdd import parsers


# Wide enough that the command line wraps no line of what it prints.
COLUMNS = "200"
# A command, a job, or a server that starts or stops, is stuck when it takes longer than this.
TIMEOUT_S = 600
# How long to wait before asking again for a job, or for a server that starts.
POLL_S = 0.05
# How long to wait for a server to say whether it is ready. It takes about 2 seconds at most to find out.
READY_TIMEOUT_S = 10
# Runs a server, and kills it when the tests end, however they end, SIGKILL included: they hold the other end of its
# standard input, and the system closes it then. A line there asks the server to stop, as `docker stop` does.
KEEPER = """
import os, subprocess, sys, threading
server = subprocess.Popen(sys.argv[1:], stdin=subprocess.DEVNULL)
def obey():
    for _ in sys.stdin:
        server.terminate()
    server.kill()
threading.Thread(target=obey, daemon=True).start()
code = server.wait()
os._exit(code if code >= 0 else 128 - code)
"""
# A value that a message gives between quotes. The apostrophe of "doesn't" opens no quote.
QUOTED = re.compile(r"""(?<!\w)(?:(['"`])(.+?)\1|“(.+?)”|‘(.+?)’)(?!\w)""")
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
# What a person draws on an image, by the words of a sentence: the resource that takes it (API-17), and the fields of
# its schema that hold its shape (API-22, API-23, DATA-8, IO-31). Each number is a sum of powers of 2, so that it is
# the same in any precision.
SHAPES: dict[str, tuple[str, dict[str, Any]]] = {
    "a box": ("bboxes", {"coords": [0.25, 0.125, 0.5, 0.75], "format": "xywh", "is_normalized": True}),
    # An L, on an image 64 wide and 48 high, as `write_images` makes them. The text is the compressed RLE of COCO.
    "a mask": ("masks", {"size": [48, 64], "counts": "X<P1`" + 30 * "0" + "h0XO" + 62 * "0" + "P;"}),
    "a polygon": (
        "multi-paths",
        {"coords": [0.25, 0.25, 0.75, 0.375, 0.5, 0.875], "num_points": [3], "is_closed": True},
    ),
    "a polyline": (
        "multi-paths",
        {"coords": [0.125, 0.5, 0.375, 0.25, 0.625, 0.75, 0.875, 0.5], "num_points": [4], "is_closed": False},
    ),
    "keypoints": (
        "keypoints",
        {
            "template_id": "coco-17",
            "coords": [number / 64 for number in range(1, 35)],
            "states": ["visible", "hidden", "invisible", *(14 * ["visible"])],
        },
    ),
}


class SetupError(RuntimeError):
    """What a test starts from could not be built. The test checks nothing then."""


@with_pattern(r'[^"]+')
def text_between_quotes(text: str) -> str:
    """Read a value that a sentence gives between quotes. It holds no quote itself."""
    return text


@with_pattern("|".join(SHAPES))
def shape_in_words(text: str) -> str:
    """Read what a sentence says that a person draws: one of SHAPES, and nothing else."""
    return text


def sentence(text: str) -> parsers.parse:
    """Read a sentence whose values between quotes are of the type `Text`, as in `my folder "{folder:Text}"`.

    A value without a type reads any text, quotes included: `the images of "{folder}"` also reads
    `the images of "monday" and "tuesday"`, which is another sentence. The type `Shape` reads what a person draws,
    as in `I draw {shape:Shape}`.
    """
    return parsers.parse(text, extra_types={"Text": text_between_quotes, "Shape": shape_in_words})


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


class Server:
    """Pixano as its user runs it: `pixano server run`, in a process of its own, with no inference and no job queue.

    It can stop and start again on the same data directory and at the same address, so `client` reaches it
    before and after. All that the first process held in memory is gone by then.

    Attributes:
        client: An HTTP client of the server.
        log: The file that holds what the server printed, since its first start.
    """

    def __init__(self, data_dir: Path) -> None:
        """Choose the address of the server, and start nothing yet."""
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            port = str(free.getsockname()[1])
        self._command = [sys.executable, "-c", KEEPER, command(), "server", "run", str(data_dir), "--port", port]
        self.log = data_dir.with_name("server.log")
        self.log.touch()  # read whatever happens, even before the first start
        self._address = f"http://127.0.0.1:{port}"
        # Not through the proxy that the environment may name: the server is on this machine.
        # Each request on a connection of its own: the server closes the one on which it answered 500, and says so to
        # nobody. The next request would fail there, and not the check that the scenario makes.
        alone = httpx.Limits(max_keepalive_connections=0)
        self.client = httpx.Client(base_url=self._address, timeout=TIMEOUT_S, trust_env=False, limits=alone)
        self._process: subprocess.Popen[bytes] | None = None

    def start(self) -> None:
        """Start the server, and wait until it is ready to serve (API-90)."""
        if self._process is not None and self._process.poll() is None:
            raise SetupError("The server was to be started, and it runs already.")
        printed = len(self.log.read_text())
        with self.log.open("ab") as log:
            self._process = subprocess.Popen(
                self._command,
                cwd=self.log.parent,
                stdin=subprocess.PIPE,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,  # the Ctrl-C of a terminal is for the tests only
            )
        deadline = time.monotonic() + TIMEOUT_S
        # The server prints its address once it holds it. Until then, another server may answer there.
        while not (self._address in self.log.read_text()[printed:] and self._is_ready()):
            if self._process.poll() is not None:
                raise SetupError(f"The server ended before it was ready:\n{self.log.read_text()}")
            if time.monotonic() > deadline:
                raise SetupError(f"The server is not ready after {TIMEOUT_S} seconds:\n{self.log.read_text()}")
            time.sleep(POLL_S)

    def stop(self) -> None:
        """Ask the server to stop, as `docker stop` does, and wait until its process has ended."""
        if self._process is None or self._process.poll() is not None:
            raise SetupError(f"The server was to be stopped, and it does not run:\n{self.log.read_text()}")
        self._process.stdin.write(b"stop\n")
        self._process.stdin.flush()
        try:
            code = self._process.wait(TIMEOUT_S)
        except subprocess.TimeoutExpired:
            raise SetupError(f"The server still runs after {TIMEOUT_S} seconds:\n{self.log.read_text()}") from None
        self._process.stdin.close()
        if code not in (0, 128 + signal.SIGTERM):
            raise SetupError(f"The server stopped with the exit code {code}:\n{self.log.read_text()}")

    def kill(self) -> None:
        """End the process of the server at once, if it runs: the server finishes nothing."""
        if self._process is not None:
            self._process.stdin.close()
            self._process.wait()

    def _is_ready(self) -> bool:
        try:
            return self.client.get("/health/ready", timeout=READY_TIMEOUT_S).status_code == httpx.codes.OK
        except httpx.TransportError:
            return False


@contextmanager
def serving(data_dir: Path) -> Iterator[Server]:
    """Serve a data directory: the server starts with the block, and no process of it is left after the block."""
    server = Server(data_dir)
    try:
        with server.client:
            server.start()
            yield server
    finally:
        server.kill()
        # pytest shows it with a test that failed: an error in the app is answered 500, and explained there only.
        print(server.log.read_text())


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
    with serving(data_dir) as server:
        return id_of_dataset(server.client, name)


def write_images(folder: Path, count: int) -> None:
    """Write a new folder of images: `image-1.png`, `image-2.png`, and so on.

    Each image is noise of its own, so no two are the same. But two folders have files of the same names, as those
    of a camera do: an image that took the place of another one of its name would be missed.
    """
    folder.mkdir(parents=True)
    for number in range(1, count + 1):
        noise = random.Random(f"{folder.name}-{number}").randbytes(64 * 48 * 3)
        Image.frombytes("RGB", (64, 48), noise).save(folder / f"image-{number}.png")


def ask_to_import(
    api: httpx.Client, folder: Path, dataset: str, *, mode: str, follow_ups: Mapping[str, bool]
) -> httpx.Response:
    """Import a folder of images through the REST API, and return the answer to its confirmation, refused or not.

    As the import form does: it uploads the folder file by file (IO-103), asks for its analysis, then
    confirms the import of the saved plan (IO-102). Raises SetupError when there is no plan to confirm.

    Args:
        api: The HTTP client.
        folder: The folder of images.
        dataset: The name of the dataset.
        mode: `create` for a new dataset, `add` for one that exists (IO-53).
        follow_ups: Whether to compute the embeddings and the statistics after the import (IO-72, IO-74).

    Returns:
        The answer of `POST /io/imports`.
    """
    session = answered(api.post("/io/uploads"), "The request of an upload session")
    for file in sorted(folder.iterdir()):
        route = f"/io/uploads/{session['upload_id']}/files/{file.name}"
        answered(api.put(route, content=file.read_bytes()), f"The upload of {file.name}")
    spec = {"dataset": {"name": dataset}, "mode": mode}
    request = {"source": session["source"], "spec": spec, "save_plan": True}
    plan = answered(api.post("/io/analyze", json=request), f"The analysis of {folder.name}")
    return api.post("/io/imports", json={"plan_id": plan["plan_id"], "spec": spec, **follow_ups})


def final_job(api: httpx.Client, job_id: str) -> dict[str, Any]:
    """Ask the REST API for an import job until it neither waits nor runs, and return it (IO-101)."""
    deadline = time.monotonic() + TIMEOUT_S
    while True:
        job = answered(api.get(f"/io/jobs/{job_id}"), f"The request of the job {job_id}")
        if job["status"] not in ("pending", "running"):
            return job
        if time.monotonic() > deadline:
            raise SetupError(f"The job {job_id} is still {job['status']} after {TIMEOUT_S} seconds.")
        time.sleep(POLL_S)


def import_folder(api: httpx.Client, folder: Path, dataset: str, *, follow_ups: Mapping[str, bool]) -> str:
    """Import a folder of images into a new dataset through the REST API, to its end, and return the id of its job."""
    what = f"The import of {folder.name} into {dataset!r}"
    answer = ask_to_import(api, folder, dataset, mode="create", follow_ups=follow_ups)
    job = final_job(api, answered(answer, what)["job_id"])
    if job["status"] != "done":
        raise SetupError(f"{what} ended with the status {job['status']}: {job['error']}")
    return job["job_id"]


def refusal(answer: httpx.Response) -> dict[str, str]:
    """Read why a request was refused: the `message`, and the `code` if the error has one (API-4)."""
    detail = answer.json()["detail"]
    return detail if isinstance(detail, dict) else {"message": str(detail)}


def says_name(message: str, name: str) -> bool:
    """Tell whether a message holds a name whole, and not as a part of another name.

    A value between quotes is that name only if it is equal to it: `'my_pets archive'` is not `my_pets`.
    Outside quotes, `my_pets_archive`, `my_pets-2`, `my_pets.v2` and the path `library/my_pets` are not
    either. There, a longer name with a space cannot be told from the rest of the sentence.
    """
    if name in [value for match in QUOTED.finditer(message) for value in match.groups()[1:]]:
        return True
    unquoted = QUOTED.sub("''", message)
    return re.search(rf"(?<![\w./\\-]){re.escape(name)}(?![\w/\\-]|\.\w)", unquoted) is not None


def create_dataset(
    api: httpx.Client, body: Mapping[str, Any], *, earlier_ids: dict[str, str | None]
) -> httpx.Response:
    """Ask the REST API for an empty dataset (API-96), and return the answer, refused or not.

    Args:
        api: The HTTP client.
        body: The body of `POST /datasets`.
        earlier_ids: Where the ID of the dataset is kept, by its name: the one that an answer 201 gives, else None. The
            first ID of a name stays.

    Returns:
        The answer of `POST /datasets`.
    """
    answer = api.post("/datasets", json=body)
    if earlier_ids.get(body["name"]) is None:
        is_made = answer.status_code == httpx.codes.CREATED
        earlier_ids[body["name"]] = answer.json().get("id") if is_made else None
    return answer


def list_datasets(api: httpx.Client) -> list[dict[str, Any]]:
    """List the datasets of the library, as the REST API describes them (API-10)."""
    return answered(api.get("/datasets"), "The list of the datasets")


def ids_of_datasets_named(api: httpx.Client, name: str) -> list[str]:
    """List the ID of each dataset of that name, so that two datasets of one name are never read as one."""
    return [listed["id"] for listed in list_datasets(api) if listed["name"] == name]


def id_of_dataset(api: httpx.Client, name: str) -> str:
    """Return the ID of a dataset that a test starts from, or raise SetupError when no dataset, or several, have it."""
    ids = ids_of_datasets_named(api, name)
    if len(ids) != 1:
        raise SetupError(f"The library holds {len(ids)} datasets named {name!r}, and the test starts from one.")
    return ids[0]


def images_of_datasets_named(api: httpx.Client, name: str) -> list[list[str]]:
    """List the images that a client sees in each dataset of that name, by the digest of their bytes.

    One list per dataset, so that two datasets of one name are never read as one. An image that a
    dataset holds twice is twice in its list. One that is listed and that a client cannot read is there as the
    status of the error, so it is never equal to an image.
    """
    datasets = []
    for dataset_id in ids_of_datasets_named(api, name):
        route = f"/datasets/{dataset_id}/images"
        page = answered(api.get(route, params={"limit": 1000}), f"The list of the images of {name!r}")
        blobs = [api.get(f"{route}/{image['id']}/blob") for image in page["items"]]
        datasets.append(
            sorted(digest(blob.content) if blob.is_success else f"error {blob.status_code}" for blob in blobs)
        )
    return datasets


def images_of_folders(*folders: Path) -> list[str]:
    """List the images of some folders together, each by the digest of its bytes."""
    return sorted(digest(file.read_bytes()) for folder in folders for file in folder.iterdir())


@dataclass(frozen=True)
class Drawing:
    """What a person drew on an image, as it was sent to the REST API.

    Attributes:
        dataset: The route of the dataset.
        resource: The resource that takes this kind of drawing, under the route of the dataset.
        row: The body that creates it: its ID, its record, its image, its object and its shape.
        answer: The answer to that request or, when its object was refused, to the one that creates the object.
    """

    dataset: str
    resource: str
    row: dict[str, Any]
    answer: httpx.Response


def draw(api: httpx.Client, shape: str, dataset: str, **attributes: Any) -> Drawing:
    """Draw a shape on an image of a dataset through the REST API, and return what was sent, refused or not.

    As the workspace does: it creates the object that the drawing is around, then the drawing, which names it (API-18,
    API-24, API-27). What the drawing says of who made it is not decided yet, so it says nothing of it. Raises
    SetupError when there is no image to draw on.

    Args:
        api: The HTTP client.
        shape: What to draw, one of SHAPES.
        dataset: The name of the dataset.
        attributes: The values of the attributes of the object (API-22).

    Returns:
        The drawing.
    """
    route = f"/datasets/{id_of_dataset(api, dataset)}"
    images = answered(api.get(f"{route}/images"), f"The list of the images of {dataset!r}")["items"]
    if not images:
        raise SetupError(f"{dataset!r} holds no image to draw on.")
    image = images[-1]  # not the first one, where a drawing that lost its image could land
    around = {"id": uuid4().hex, "record_id": image["record_id"], **attributes}
    resource, fields = SHAPES[shape]
    row = {
        "id": uuid4().hex,
        "record_id": image["record_id"],
        "view_id": image["id"],
        "entity_id": around["id"],
        **fields,
    }
    answer = api.post(f"{route}/entities", json=around)
    if answer.status_code == httpx.codes.CREATED:
        answer = api.post(f"{route}/{resource}", json=row)
    return Drawing(dataset=route, resource=resource, row=row, answer=answer)


def rows_like(api: httpx.Client, drawing: Drawing, resource: str, sent: Mapping[str, Any]) -> list[dict[str, Any]]:
    """List the rows of a resource in the whole dataset of a drawing, each by the fields of a row that was sent.

    They can then be compared with it: a copy on another image is one row more.
    """
    page = answered(api.get(f"{drawing.dataset}/{resource}"), f"The list of the {resource}")
    return [{field: listed.get(field) for field in sent} for listed in page["items"]]


def digest(content: bytes) -> str:
    """Name some bytes, shortly enough to read in the message of a failed check."""
    return hashlib.sha256(content).hexdigest()[:12]
