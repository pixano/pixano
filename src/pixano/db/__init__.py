# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The SQL layer: the only code that reaches the production database.

The production database holds what produces the datasets, never their rows. Its engine is PostgreSQL
or SQLite, behind the same tables and the same migrations (specs/architecture/overview.md, ARCH-5 to
ARCH-7, ARCH-60 and ARCH-63).

- `engine`: a deployment's database, and the connections to it.
- `tables`: its tables.
- `schema`: its migrations, which `pixano init` alone applies, and the check a server makes.
- `settings`: which database a deployment configures.
- `library`: the record that the default library was set up.
- `catalogue`: the datasets that the library holds.
- `descriptions`: the rows that describe each of them.

One thing is out of the layer so far: the queue of jobs. The worker owns its tables, and the app and
the worker reach them with SQL of their own.
"""

from .catalogue import Catalogue, CatalogueEntry, ListedDataset
from .engine import (
    DATABASE_FAILED,
    DATABASE_URL_VARIABLE,
    Database,
    DatabaseNotReadyError,
    DatabaseUnreachableError,
    ProductionDatabaseError,
    default_database_url,
    is_sqlite,
)
from .library import open_default_library, set_up_default_library
from .schema import MigrationInterruptedError, check_schema, expected_version, probe_schema, set_up_database
from .settings import DatabaseSettings, deployment_database_url


__all__ = [
    "Catalogue",
    "CatalogueEntry",
    "DATABASE_FAILED",
    "DATABASE_URL_VARIABLE",
    "Database",
    "DatabaseNotReadyError",
    "DatabaseSettings",
    "DatabaseUnreachableError",
    "ListedDataset",
    "MigrationInterruptedError",
    "ProductionDatabaseError",
    "check_schema",
    "default_database_url",
    "deployment_database_url",
    "expected_version",
    "is_sqlite",
    "open_default_library",
    "probe_schema",
    "set_up_database",
    "set_up_default_library",
]
