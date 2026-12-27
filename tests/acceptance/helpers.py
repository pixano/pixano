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
import sysconfig
import time
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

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
# How long to wait for a server to say whether it is ready. It looks for that answer for 5 seconds at most.
READY_TIMEOUT_S = 10
# What ends the tests before their time: a timeout or `kill`, a closed terminal, which Windows does not signal, and
# Ctrl-C. Ctrl-C comes last: once it is given back to Python, it can raise KeyboardInterrupt at any moment, and the
# others are given back by then.
ENDING_SIGNALS = tuple(getattr(signal, name) for name in ("SIGTERM", "SIGHUP", "SIGINT") if hasattr(signal, name))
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


class SetupError(RuntimeError):
    """What a test starts from could not be built. The test checks nothing then."""


@with_pattern(r'[^"]+')
def text_between_quotes(text: str) -> str:
    """Read a value that a sentence gives between quotes. It holds no quote itself."""
    return text


def sentence(text: str) -> parsers.parse:
    """Read a sentence whose values between quotes are of the type `Text`, as in `my folder "{folder:Text}"`.

    A value without a type reads any text, quotes included: `the images of "{folder}"` also reads
    `the images of "monday" and "tuesday"`, which is another sentence.
    """
    return parsers.parse(text, extra_types={"Text": text_between_quotes})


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


class Interruption:
    """A signal that ends the tests before their time. It ends them as Ctrl-C does, so what they started ends too.

    It raises KeyboardInterrupt once, however many signals come, and only where it is let in. Anywhere else it waits:
    no signal, first or second, cuts short the end of what the tests started.
    """

    def __init__(self) -> None:
        """Let no signal in yet."""
        self._let_in = False
        self._came = False
        self._raised = False

    @contextmanager
    def handled(self) -> Iterator[None]:
        """Handle the signals during a block. One that still waits at its end is raised there."""
        # Not a signal that is ignored, as under `nohup`, or that something else handles.
        usual = (signal.SIG_DFL, signal.default_int_handler)
        handlers = {each: signal.getsignal(each) for each in ENDING_SIGNALS if signal.getsignal(each) in usual}
        for each in handlers:
            signal.signal(each, self._receive)
        try:
            yield
        finally:
            for each, handler in handlers.items():
                signal.signal(each, handler)
            self._raise_once()

    @contextmanager
    def let_in(self, let_in: bool = True) -> Iterator[None]:
        """Let the signals in during a block, or keep them waiting until its end."""
        before, self._let_in = self._let_in, let_in
        try:
            if let_in:
                self._raise_once()
            yield
        finally:
            self._let_in = before
            if before:
                self._raise_once()

    def _receive(self, *_: object) -> None:
        self._came = True
        if self._let_in:
            self._raise_once()

    def _raise_once(self) -> None:
        if self._came and not self._raised:
            self._raised = True
            raise KeyboardInterrupt


class Server:
    """Pixano as its user runs it: `pixano server run`, in a process of its own, with no inference and no job queue.

    It can stop and start again on the same data directory and at the same address, so `client` reaches it
    before and after. All that the first process held in memory is gone by then.

    Attributes:
        client: An HTTP client of the server.
        log: The file that holds what the server printed, since its first start.
    """

    def __init__(self, data_dir: Path, interruption: Interruption) -> None:
        """Choose the address of the server, and start nothing yet."""
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            port = str(free.getsockname()[1])
        self._command = [command(), "server", "run", str(data_dir), "--port", port]
        self.log = data_dir.with_name("server.log")
        self.log.touch()  # read whatever happens, even before the first start
        self._address = f"http://127.0.0.1:{port}"
        # Not through the proxy that the environment may name: the server is on this machine.
        self.client = httpx.Client(base_url=self._address, timeout=TIMEOUT_S, trust_env=False)
        self._interruption = interruption
        self._process: subprocess.Popen[bytes] | None = None

    # A signal waits while these methods act on the process. One that came before the process is known would leave it
    # running, and one in the middle of `poll()` can leave the lock of `Popen` taken: `wait()` would then never end.

    def start(self) -> None:
        """Start the server, and wait until it is ready to serve (API-90)."""
        with self._interruption.let_in(False):
            if self._process is not None and self._process.poll() is None:
                raise SetupError("The server was to be started, and it runs already.")
            printed = len(self.log.read_text())
            with self.log.open("ab") as log:
                self._process = subprocess.Popen(
                    self._command, cwd=self.log.parent, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT
                )
            deadline = time.monotonic() + TIMEOUT_S
            # The server prints its address once it holds it. Until then, another server may answer there.
            while not (self._address in self.log.read_text()[printed:] and self._is_ready()):
                if self._process.poll() is not None:
                    raise SetupError(f"The server ended before it was ready:\n{self.log.read_text()}")
                self._pause(deadline, "is not ready")

    def stop(self) -> None:
        """Ask the server to stop, as `docker stop` does, and wait until its process has ended."""
        with self._interruption.let_in(False):
            if self._process is None or self._process.poll() is not None:
                raise SetupError(f"The server was to be stopped, and it does not run:\n{self.log.read_text()}")
            self._process.terminate()
            deadline = time.monotonic() + TIMEOUT_S
            while (code := self._process.poll()) is None:
                self._pause(deadline, "still runs")
            if code not in (0, -signal.SIGTERM):
                raise SetupError(f"The server stopped with the exit code {code}:\n{self.log.read_text()}")

    def kill(self) -> None:
        """End the process of the server at once, if it runs: the server finishes nothing."""
        with self._interruption.let_in(False):
            if self._process is not None:
                self._process.kill()
                self._process.wait()

    def _pause(self, deadline: float, what: str) -> None:
        """Wait before looking at the server again, or raise SetupError when it is late. A signal can end the wait."""
        if time.monotonic() > deadline:
            raise SetupError(f"The server {what} after {TIMEOUT_S} seconds:\n{self.log.read_text()}")
        with self._interruption.let_in():
            time.sleep(POLL_S)

    def _is_ready(self) -> bool:
        try:
            return self.client.get("/health/ready", timeout=READY_TIMEOUT_S).status_code == httpx.codes.OK
        except httpx.TransportError:
            return False


@contextmanager
def serving(data_dir: Path) -> Iterator[Server]:
    """Serve a data directory: the server starts with the block, and no process of it is left after the block."""
    interruption = Interruption()
    server = Server(data_dir, interruption)
    with interruption.handled():
        try:
            with interruption.let_in(), server.client:
                server.start()
                yield server
        finally:
            server.kill()
            # pytest shows it with a test that failed: an error in the app is answered 500, and explained there only.
            print(server.log.read_text())


def succeeded(answer: httpx.Response, what: str) -> httpx.Response:
    """Return an answer that a test needs to go on, or raise SetupError when it is an error."""
    if not answer.is_success:
        raise SetupError(f"{what} was answered {answer.status_code}: {answer.text}")
    return answer


def answered(answer: httpx.Response, what: str) -> Any:
    """Return the JSON of an answer that a test needs to go on, or raise SetupError when it is an error."""
    return succeeded(answer, what).json()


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
    dataset holds twice is twice in its list.
    """
    datasets = []
    for dataset_id in ids_of_datasets_named(api, name):
        route = f"/datasets/{dataset_id}/images"
        page = answered(api.get(route, params={"limit": 1000}), f"The list of the images of {name!r}")
        blobs = [api.get(f"{route}/{image['id']}/blob") for image in page["items"]]
        datasets.append(sorted(digest(succeeded(blob, f"An image of {name!r}").content) for blob in blobs))
    return datasets


def images_of_folders(*folders: Path) -> list[str]:
    """List the images of some folders together, each by the digest of its bytes."""
    return sorted(digest(file.read_bytes()) for folder in folders for file in folder.iterdir())


def digest(content: bytes) -> str:
    """Name some bytes, shortly enough to read in the message of a failed check."""
    return hashlib.sha256(content).hexdigest()[:12]
