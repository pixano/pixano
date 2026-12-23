# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

import signal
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
        try:
            with _terminated_like_ctrl_c():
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
def _terminated_like_ctrl_c() -> Iterator[None]:
    """Let `docker stop`, or a cluster, cut a migration off as Ctrl-C does, rather than without a word."""
    before = signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, before)


def _database_url(data_dir: str) -> str:
    if urlparse(data_dir).scheme == "s3":
        from s3path import S3Path

        return deployment_database_url(S3Path.from_uri(data_dir))
    return deployment_database_url(Path(data_dir))
