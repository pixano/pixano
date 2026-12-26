# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""An app served on a production database of its own, which the code of `pixano init` made.

The database is a SQLite file, as where nothing is configured. With PIXANO_TEST_ENGINE=postgresql, the
same tests run on PostgreSQL: each app then gets an empty schema on the server that
PIXANO_TEST_DATABASE_URL names, in a database beside the one it names, which holds the queue.
"""

import atexit
import os
import tempfile
import uuid
from functools import cache
from pathlib import Path
from weakref import WeakSet

import psycopg
from fastapi import FastAPI
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from s3path import S3Path

from pixano.api.main import create_app
from pixano.api.settings import Settings
from pixano.datasets import Dataset
from pixano.db import (
    Catalogue,
    Database,
    DatabaseUnreachableError,
    default_database_url,
    is_sqlite,
    set_up_database,
)


# Never PIXANO_DATABASE_URL: a developer running the stack has that one exported.
TEST_DATABASE_URL_VARIABLE = "PIXANO_TEST_DATABASE_URL"
ON_POSTGRESQL = os.environ.get("PIXANO_TEST_ENGINE") == "postgresql"


# The databases that the tests opened: no app of a test is stopped, which would close its own.
_opened: WeakSet[Database] = WeakSet()


def close_databases() -> None:
    """Give back the connections of every database that is open here. One that is still used connects again."""
    for database in list(_opened):
        database.close()


def has_postgresql() -> bool:
    """Whether the tests were given a PostgreSQL server."""
    return bool(os.environ.get(TEST_DATABASE_URL_VARIABLE))


def create_database(prefix: str, encoding: str | None = None) -> tuple[str, str]:
    """Make an empty database on the tests' PostgreSQL server; return its name and its URL."""
    url = os.environ[TEST_DATABASE_URL_VARIABLE]
    name = f"{prefix}_{uuid.uuid4().hex}"
    query = sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name))
    if encoding is not None:
        query += sql.SQL(" TEMPLATE template0 LC_COLLATE 'C' LC_CTYPE 'C' ENCODING {}").format(encoding)
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute(query)
    return name, make_conninfo(**{**conninfo_to_dict(url), "dbname": name})


def drop_database(name: str) -> None:
    """Drop a database that `create_database` made, whoever is still connected to it."""
    with psycopg.connect(os.environ[TEST_DATABASE_URL_VARIABLE], autocommit=True) as admin:
        admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


@cache
def _shared_database() -> str:
    """The database where each app gets a schema: one for the session, since making one takes a while."""
    name, url = create_database("pixano_apps")
    atexit.register(drop_database, name)
    return url


def _empty_schema() -> str:
    """The URL of an empty schema, which a connection made with it sees alone."""
    url = _shared_database()
    name = f"app_{uuid.uuid4().hex}"
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(name)))
    return make_conninfo(url, options=f"-csearch_path={name}")


def _is_temporary(folder: Path | S3Path) -> bool:
    return not isinstance(folder, S3Path) and folder.resolve().is_relative_to(Path(tempfile.gettempdir()).resolve())


def put_in_library(catalogue: Catalogue, *folders: str) -> None:
    """Give a row to datasets that a test made in the folder of the library. No folder names all of them."""
    known = {catalogue.folder_of(entry) for entry in catalogue.list_datasets()}
    made = sorted(info.parent.name for info in catalogue.library_dir.glob("[!.]*/info.json"))
    for folder in folders or made:
        path = catalogue.library_dir / folder
        if path not in known:
            with catalogue.adding(Dataset(path), folder):
                pass


def catalogue_of(data_dir: Path) -> Catalogue:
    """The catalogue of a data directory, in its SQLite file, once it names what a test made in its library."""
    database = Database(default_database_url(data_dir), create=True)
    set_up_database(database, wait_s=0)
    _opened.add(database)
    catalogue = Catalogue(database, data_dir / "library")
    put_in_library(catalogue)
    return catalogue


def deploy(settings: Settings) -> FastAPI:
    """The app of a deployment, once `pixano init` was run on it, whose library holds what a test made in its folder.

    A deployment whose PostgreSQL does not answer is deployed as it is: its server starts, and waits.
    """
    if not settings.database_url or is_sqlite(settings.database_url):
        if ON_POSTGRESQL:
            settings.database_url = _empty_schema()
        elif not _is_temporary(settings.data_dir):
            # The folder the tests run in, where a test names none. Never a folder that somebody uses.
            settings.database_url = default_database_url(Path(tempfile.mkdtemp()))
    database = Database(settings.database_url, create=True)
    try:
        set_up_database(database, wait_s=0)
        if not isinstance(settings.library_dir, S3Path):
            put_in_library(Catalogue(database, settings.library_dir))
    except DatabaseUnreachableError:
        pass
    finally:
        database.close()
    app = create_app(settings)
    _opened.add(app.state.database)
    return app
