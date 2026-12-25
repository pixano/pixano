# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Which production database a deployment configures: read in one place, by the server and the commands."""

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from s3path import S3Path

from .engine import DATABASE_URL_VARIABLE, default_database_url


class DatabaseSettings(BaseSettings):
    """The setting of the production database, which the settings of the server extend.

    Attributes:
        database_url: A PostgreSQL connection URL, or the URL of a SQLite file. Empty when the
            deployment configures none.
    """

    # An error is printed, and logged: it must not show the values, some of which are secrets.
    model_config = SettingsConfigDict(hide_input_in_errors=True)

    # The field's name alone would read DATABASE_URL; the alias makes it read the worker's
    # variable, so that a single value configures both components.
    database_url: str = Field(default="", validation_alias=DATABASE_URL_VARIABLE)


def deployment_database_url(data_dir: Path | S3Path) -> str:
    """The database that the environment configures, or the default one of the data directory.

    For the commands that need no other setting of the deployment.
    """
    return DatabaseSettings().database_url or default_database_url(data_dir)
