# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""How a server that `pixano server run` started ends."""

import signal
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from pixano.cli import app


pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Windows ends a process without a signal")


@pytest.fixture(autouse=True)
def deployment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PIXANO_DATABASE_URL", raising=False)
    assert CliRunner().invoke(app, ["init", str(tmp_path)]).exit_code == 0


@contextmanager
def _server(data_dir: Path, changes: str) -> Iterator[tuple[subprocess.Popen[str], str]]:
    """A server in a process of its own, where a script changes something first; and its address."""
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = str(free.getsockname()[1])
    script = f"{changes}\nfrom pixano.cli import app\napp()"
    command = [sys.executable, "-c", script, "server", "run", str(data_dir), "--port", port]
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True) as process:
        try:
            yield process, f"http://127.0.0.1:{port}"
        finally:
            process.kill()


def test_a_probe_that_hangs_does_not_hold_its_end(tmp_path: Path) -> None:
    """The storage may hang for good, and Python waits for the threads of an executor before it ends.

    By Ctrl-C: `docker stop` ends the first process of a container in the same way, and any other at once.
    """
    changes = """
import threading
from pixano.api.routers import health
def hang(_):
    print("hanging", flush=True)
    threading.Event().wait()
health._library_directory_exists = hang
"""
    with _server(tmp_path, changes) as (server, address):
        deadline = time.monotonic() + 30
        while True:
            try:
                assert httpx.get(f"{address}/health/ready", timeout=10).json()["missing"] == ["storage"]
                break
            except httpx.ConnectError:
                assert time.monotonic() < deadline, "the server does not serve"
                time.sleep(0.05)
        assert server.stdout.readline() == "hanging\n"

        server.send_signal(signal.SIGINT)

        server.wait(timeout=5)


def test_it_obeys_a_signal_before_it_serves(tmp_path: Path) -> None:
    """`docker stop`: for the first process of a container, the system ignores a signal that has no handler."""
    changes = """
import signal, time
from pixano.api import startup
def check(*_, **__):
    print(signal.getsignal(signal.SIGTERM) is not signal.SIG_DFL, flush=True)
    time.sleep(60)
startup.check_schema = check
"""
    with _server(tmp_path, changes) as (server, _):
        assert server.stdout.readline() == "True\n"

        server.terminate()

        assert server.wait(timeout=5) == -signal.SIGTERM


def test_it_obeys_a_signal_that_comes_as_it_begins_to_wait(tmp_path: Path) -> None:
    """Python sees that one when the wait ends, as it does one that another thread gets."""
    changes = """
import signal, time
from pixano.api import startup
def check(*_, **__):
    time.sleep(0.5)
    print("told", flush=True)
    signal.raise_signal(signal.SIGTERM)
    time.sleep(60)
startup.check_schema = check
"""
    with _server(tmp_path, changes) as (server, _):
        assert server.stdout.readline() == "told\n"

        assert server.wait(timeout=2) == -signal.SIGTERM
