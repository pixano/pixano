# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import boto3
from pydantic import ConfigDict, Field, PrivateAttr, ValidationInfo, field_validator, model_validator
from pydantic_settings import BaseSettings
from s3path import S3Path, register_configuration_parameter
from typing_extensions import Self

from pixano.db.engine import DATABASE_URL_VARIABLE, default_database_url, is_sqlite


class Settings(BaseSettings):
    """Pixano app settings.

    Attributes:
        data_dir: Root data directory. If library_dir or models_dir are not provided,
            they are derived as data_dir/library and data_dir/models respectively.
        library_dir: Local or S3 path to dataset library. Overrides data_dir/library if provided.
        models_dir: Models directory as Path. Overrides data_dir/models if provided. Must be provided
            if library_dir is an S3 path.
        aws_endpoint: S3 endpoint URL, use 'AWS' if not provided.
            Used if library_dir is an S3 path.
        aws_region: S3 region name, not always required for private storages.
            Used if library_dir is an S3 path.
        aws_access_key: S3 AWS access key. Used if library_dir is an S3 path.
        aws_secret_key: S3 AWS secret key. Used if library_dir is an S3 path.
        inference_providers: Dictionary of connected inference providers (InferenceProvider instances),
            keyed by name.
        default_inference_provider: Name of the default inference provider to use.
        database_url: The production database: a PostgreSQL connection URL, shared with pixano-worker,
            or the URL of a SQLite file. Unset or empty means the SQLite file
            data_dir/.pixano/pixano.sqlite. Set it with PIXANO_DATABASE_URL.
        embeddings_after_import: Whether an import queues the embeddings job of what it imported
            when the request does not say, where the job can run: a job queue reachable, a worker
            that declared the job, and a model to name. Set it with PIXANO_EMBEDDINGS_AFTER_IMPORT.
        embeddings_model: The model the embeddings job runs after an import whose request names
            none. Unset, the first embeddings model the inference serves. Set it with
            PIXANO_EMBEDDINGS_MODEL.
        statistics_after_import: Whether an import queues the statistics job of the default
            statistics, for the dataset's overview, when the request does not say, where the job can
            run: a job queue reachable, and a worker that declared the job. Set it with
            PIXANO_STATISTICS_AFTER_IMPORT.
        cors_origins: Explicit list of origins allowed to make cross-origin requests. Defaults to an
            empty list, which disables CORS entirely (the app is same-origin in both development,
            via the Vite dev proxy, and production, where the UI is bundled into this app). Set it
            via the CORS_ORIGINS environment variable to production origins only, e.g.
            CORS_ORIGINS='["https://pixano.example.com"]'. Localhost development ports must never be
            added here.
        activate_ui_v1_0: Whether the v1.0 workspace UI (ui/apps/web) can be reached. Off by default:
            the app serves the legacy UI and hides the button that switches to the new one. Set it
            with the ACTIVATE_UI_V1_0 environment variable.
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    data_dir: Path | S3Path = Path.cwd()
    library_dir: Path | S3Path = Path.cwd() / "library"
    models_dir: Path | None = None
    aws_endpoint: str | None = None
    aws_region: str | None = None
    aws_access_key: str | None = None
    aws_secret_key: str | None = None
    # The field's name alone would read DATABASE_URL; the alias makes it read the worker's
    # variable, so that a single value configures both components.
    database_url: str = Field(default="", validation_alias=DATABASE_URL_VARIABLE)
    # With the PIXANO_ prefix of the deployment's other variables (`.env.example`), as the queue's URL.
    embeddings_after_import: bool = Field(default=True, validation_alias="PIXANO_EMBEDDINGS_AFTER_IMPORT")
    embeddings_model: str | None = Field(default=None, validation_alias="PIXANO_EMBEDDINGS_MODEL")
    statistics_after_import: bool = Field(default=True, validation_alias="PIXANO_STATISTICS_AFTER_IMPORT")
    inference_providers: dict[str, Any] = {}
    default_inference_provider: str | None = None
    cors_origins: list[str] = []
    activate_ui_v1_0: bool = False

    _library_is_named: bool = PrivateAttr(default=True)

    @property
    def queue_url(self) -> str | None:
        """The database of the job queue, or None where there is no queue.

        The queue runs on PostgreSQL only: a production database on SQLite has none.
        """
        return None if is_sqlite(self.database_url) else self.database_url

    @property
    def default_library_dir(self) -> Path | None:
        """The local folder data_dir/library, which Pixano makes once.

        None when the configuration names the library, which is then never made, or keeps it on S3.
        """
        if self._library_is_named or isinstance(self.library_dir, S3Path):
            return None
        return self.library_dir

    @field_validator("embeddings_after_import", "embeddings_model", "statistics_after_import", mode="before")
    @classmethod
    def _empty_is_unset(cls, value: Any, info: ValidationInfo) -> Any:
        # A deployment file that leaves a variable empty — `PIXANO_EMBEDDINGS_MODEL=` — means its
        # default, not a value: an empty boolean would otherwise stop the server from starting.
        if value == "" and info.field_name is not None:
            return cls.model_fields[info.field_name].default
        return value

    @field_validator("data_dir", mode="before")
    @classmethod
    def _validate_before_data_dir(cls, data_dir: Any):
        if isinstance(data_dir, str):
            if urlparse(data_dir).scheme == "s3":
                return S3Path.from_uri(data_dir)
            return Path(data_dir)
        return data_dir

    @field_validator("library_dir", mode="before")
    @classmethod
    def _validate_before_library_dir(cls, library_dir: Any):
        if isinstance(library_dir, str):
            if urlparse(library_dir).scheme == "s3":
                library_dir = S3Path.from_uri(library_dir)
                return library_dir
            return Path(library_dir)
        return library_dir

    @field_validator("models_dir", mode="before")
    @classmethod
    def _validate_before_model_dir(cls, models_dir: Any):
        if isinstance(models_dir, str):
            return Path(models_dir)
        return models_dir

    @model_validator(mode="after")
    def _validate_after_model(self) -> Self:
        # Derive library_dir from data_dir if not explicitly provided
        self._library_is_named = "library_dir" in self.model_fields_set
        if not self._library_is_named:
            self.library_dir = self.data_dir / "library"
        self.database_url = self.database_url or default_database_url(self.data_dir)

        # Setup S3 library directory
        if isinstance(self.library_dir, S3Path):
            try:
                register_configuration_parameter(
                    self.library_dir,
                    resource=boto3.resource(
                        "s3",
                        endpoint_url=self.aws_endpoint,
                        region_name=self.aws_region,
                        aws_access_key_id=self.aws_access_key,
                        aws_secret_access_key=self.aws_secret_key,
                    ),
                )
            except Exception as e:
                raise ValueError(
                    "ERROR: Could not register S3 library_dir.\n"
                    "You have to set the following environment variables:\n"
                    "- AWS_ENDPOINT: S3 endpoint URL, use 'AWS' if not provided\n"
                    "- AWS_REGION: S3 region name, not always required "
                    "for private storages\n"
                    "- AWS_ACCESS_KEY: S3 AWS access key\n"
                    "- AWS_SECRET_KEY: S3 AWS secret key"
                ) from e

        # Check if local model directory is provided
        if isinstance(self.library_dir, S3Path) and self.models_dir is None:
            raise AttributeError(
                "When using S3 storage for the library, runtime models (.onnx files) must be "
                "stored locally and their directory must be provided with 'model_dir'."
            )
        elif self.models_dir is None:
            self.models_dir = self.data_dir / "models"
        return self


@lru_cache
def get_settings() -> Settings:
    """Get app settings.

    Returns:
        App settings.
    """
    return Settings()
