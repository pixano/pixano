# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

import os
import signal
import subprocess
import sys
import threading
import time
from contextlib import suppress
from pathlib import Path

import pytest
from typer.testing import CliRunner

from pixano.cli import app, init
from pixano.db import expected_version


runner = CliRunner()


@pytest.fixture(autouse=True)
def no_database_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PIXANO_DATABASE_URL", raising=False)


class TestInit:
    def test_it_makes_the_database_and_nothing_else(self, tmp_path: Path) -> None:
        """The folders of the library and of the models are not its own to make (ARCH-60, ARCH-63)."""
        result = runner.invoke(app, ["init", str(tmp_path / "data")])

        assert result.exit_code == 0, result.output
        assert "Initialized" in result.output and expected_version() in result.output
        made = [path.relative_to(tmp_path / "data") for path in (tmp_path / "data").rglob("*")]
        assert made == [Path("pixano.sqlite")]

    def test_run_again_it_changes_nothing(self, tmp_path: Path) -> None:
        runner.invoke(app, ["init", str(tmp_path)])
        file = tmp_path / "pixano.sqlite"
        before = file.read_bytes()

        result = runner.invoke(app, ["init", str(tmp_path)])

        assert result.exit_code == 0
        assert "up to date" in result.output
        assert file.read_bytes() == before

    @pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root writes any folder")
    def test_a_data_directory_that_it_may_not_write_is_named(self, tmp_path: Path) -> None:
        """A mounted folder of another user, say."""
        data_dir = tmp_path / "data"
        data_dir.mkdir(mode=0o555)

        result = runner.invoke(app, ["init", str(data_dir)])

        assert result.exit_code == 1
        assert result.output.endswith(f"no right to write {data_dir}\n")
        assert list(data_dir.iterdir()) == []

    def test_postgresql_leaves_the_data_directory_alone(self, tmp_path: Path, monkeypatch, postgresql_url) -> None:
        monkeypatch.setenv("PIXANO_DATABASE_URL", postgresql_url)

        result = runner.invoke(app, ["init", str(tmp_path / "data")])

        assert result.exit_code == 0, result.output
        assert "PostgreSQL" in result.output and postgresql_url not in result.output
        assert not (tmp_path / "data").exists()

    @pytest.mark.parametrize("cut_off", [signal.SIGINT, signal.SIGTERM])
    def test_a_run_that_is_cut_off_says_to_run_it_again(self, tmp_path: Path, cut_off: signal.Signals) -> None:
        """Ctrl-C, and what `docker stop` sends. The first migration is held while the signal comes."""
        script = """
import sys, time
from pixano.cli import app
from pixano.db import schema
apply = schema._apply
def slow(*args):
    apply(*args)
    print("migrating", flush=True)
    time.sleep(60)
schema._apply = slow
app(["init", sys.argv[1]])
"""
        command = [sys.executable, "-c", script, str(tmp_path / "data")]
        with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as process:
            assert process.stdout.readline() == "migrating\n"
            process.send_signal(cut_off)
            _, errors = process.communicate(timeout=30)

        assert process.returncode == 1, errors
        assert "Error: " in errors and "run `pixano init` again" in errors
        assert "Traceback" not in errors
        assert "Initialized" in runner.invoke(app, ["init", str(tmp_path / "data")]).output

    def test_a_signal_that_is_ignored_stays_so(self, tmp_path: Path) -> None:
        """A shell has what a script leaves in the background ignore the Ctrl-C of its terminal."""
        script = """
import signal, sys
from pixano.cli import app
from pixano.db import schema
signal.signal(signal.SIGINT, signal.SIG_IGN)
apply = schema._apply
def signalled(*args):
    signal.raise_signal(signal.SIGINT)
    apply(*args)
schema._apply = signalled
app(["init", sys.argv[1]])
"""
        command = [sys.executable, "-c", script, str(tmp_path / "data")]
        done = subprocess.run(command, capture_output=True, text=True, timeout=30)

        assert done.returncode == 0, done.stderr
        assert "Initialized" in done.stdout

    @pytest.mark.parametrize("cut_off", [signal.SIGINT, signal.SIGTERM])
    def test_so_does_one_on_a_server_that_hangs(
        self, tmp_path: Path, monkeypatch, freezing_url: tuple[str, threading.Event], cut_off: signal.Signals
    ) -> None:
        """psycopg asks it to stop, for 5 s, then waits for the answer for as long as it takes. A supervisor
        does not: Docker was seen to kill a command 3 s after the signal, without a word."""
        url, frozen = freezing_url
        script = """
import sys
from pixano.cli import app
from pixano.db import schema
apply = schema._apply
def then_ask(connection, *args):
    apply(connection, *args)
    print("migrating", flush=True)
    sys.stdin.readline()
    connection.exec_driver_sql("SELECT 1")
schema._apply = then_ask
app(["init", sys.argv[1]])
"""
        monkeypatch.setenv("PIXANO_DATABASE_URL", url)
        command = [sys.executable, "-c", script, str(tmp_path / "data")]
        pipes = {"stdin": subprocess.PIPE, "stdout": subprocess.PIPE, "stderr": subprocess.PIPE}
        with subprocess.Popen(command, text=True, **pipes) as process:
            try:
                assert process.stdout.readline() == "migrating\n"
                frozen.set()
                process.stdin.write("\n")
                process.stdin.flush()
                time.sleep(0.5)  # it asks, and waits
                process.send_signal(cut_off)
                _, errors = process.communicate(timeout=3)
            finally:
                process.kill()

        assert process.returncode == 1, errors
        assert "Error: " in errors and "run `pixano init` again" in errors and "it was cut off" in errors
        assert "Traceback" not in errors
        frozen.clear()
        assert "Initialized" in runner.invoke(app, ["init", str(tmp_path / "data")]).output

    def test_one_whose_messages_nobody_reads_ends_all_the_same(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """`pixano init … 2>&1 | tee log`: Ctrl-C ends `tee` too, and a pipe without a reader takes no message."""
        ended: list[int] = []
        monkeypatch.setattr(os, "_exit", ended.append)
        reader, writer = os.pipe()
        os.close(reader)
        nobody = os.fdopen(writer, "w")
        monkeypatch.setattr(sys, "stderr", nobody)

        with suppress(OSError):
            init._end_now()

        assert ended == [1]
        with suppress(OSError):
            nobody.close()

    @pytest.mark.parametrize(
        ("data_dir", "url", "reason"),
        [
            ("data", "postgres//pixano:s3cret@db/pixano", "PIXANO_DATABASE_URL cannot be read"),
            ("s3://bucket/data", "", "PIXANO_DATABASE_URL"),
        ],
    )
    def test_a_database_that_cannot_be_is_an_error(
        self, tmp_path: Path, monkeypatch, data_dir: str, url: str, reason: str
    ) -> None:
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("PIXANO_DATABASE_URL", url)

        result = runner.invoke(app, ["init", data_dir])

        assert result.exit_code == 1
        assert result.output.startswith("Error: ") and reason in result.output
        assert "s3cret" not in result.output
        assert list(tmp_path.iterdir()) == []
