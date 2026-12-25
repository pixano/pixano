# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

import os
import signal
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlparse

import typer

from pixano.db import (
    Database,
    ProductionDatabaseError,
    deployment_database_url,
    expected_version,
    set_up_database,
)


CUT_OFF_S = 2.0
"""How long a run that is cut off may take to end. Docker kills a command 10 s after the signal, or 3 s."""


def init(
    data_dir: str = typer.Argument(..., help="The deployment's data directory."),
) -> None:
    """Set up a deployment, or upgrade it: create its production database and apply the migrations it lacks.

    Run it once at the install, and once at each upgrade, before the new version of the server and of
    the worker starts. Run again, it changes nothing.

    The database is the PostgreSQL one that PIXANO_DATABASE_URL names, or, without it, a SQLite file
    in the data directory. The folders of the library and of the models are made when Pixano first
    needs them.
    """
    try:
        url = _database_url(data_dir)
        database = Database(url, create=True)
        with _cut_off_by_signals():
            try:
                applied = set_up_database(
                    database, on_wait=lambda reason: typer.echo(f"Waiting for the database: {reason}", err=True)
                )
            finally:
                database.close()
    except (ProductionDatabaseError, OSError, ValueError) as error:
        typer.echo(f"Error: {error}", err=True)
        raise typer.Exit(code=1) from None
    where = database.sqlite_path or "PostgreSQL"
    if applied:
        typer.echo(f"Initialized the production database ({where}), now at version {applied[-1]}.")
    else:
        typer.echo(f"The production database ({where}) is up to date, at version {expected_version()}.")


@contextmanager
def _cut_off_by_signals() -> Iterator[None]:
    """Let `docker stop`, or a cluster, cut a migration off as Ctrl-C does, rather than without a word.

    psycopg then asks PostgreSQL to cancel the query, and waits for the answer. One that hangs gives none, and the
    process ends without it: what was not committed goes with the connection.
    """
    waits: list[threading.Timer] = []

    def cut_off(*_: object) -> None:
        waits.append(threading.Timer(CUT_OFF_S, _end_now))
        waits[-1].daemon = True
        waits[-1].start()
        raise KeyboardInterrupt

    # Not one that is ignored: a shell asks that of what a script leaves in the background.
    obeyed = [each for each in (signal.SIGINT, signal.SIGTERM) if signal.getsignal(each) is not signal.SIG_IGN]
    before = {number: signal.signal(number, cut_off) for number in obeyed}
    try:
        yield
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)
        for wait in waits:
            wait.cancel()


def _end_now() -> None:
    try:
        typer.echo(
            "Error: the migrations of the production database may not be finished, run `pixano init` again: "
            "it was cut off, and the database does not answer",
            err=True,
        )
    finally:  # who reads the messages may be gone
        os._exit(1)


def _database_url(data_dir: str) -> str:
    if urlparse(data_dir).scheme == "s3":
        from s3path import S3Path

        return deployment_database_url(S3Path.from_uri(data_dir))
    return deployment_database_url(Path(data_dir))
