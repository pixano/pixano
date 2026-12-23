# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Shared pytest configuration for the v2 test surface."""

import os
import sys

import pytest


# A developer running the stack has these exported. Read from the environment by every `Settings`,
# they would have a test write into the developer's own library, migrate its database, or queue real
# jobs: the tests that need a queue reach it through PIXANO_TEST_DATABASE_URL, and set what they need.
# Every variable that `Settings` reads is here (`tests/test_isolation.py`).
DEPLOYMENT_VARIABLES = (
    "ACTIVATE_UI_V1_0",
    "AWS_ACCESS_KEY",
    "AWS_ENDPOINT",
    "AWS_REGION",
    "AWS_SECRET_KEY",
    "CORS_ORIGINS",
    "DATA_DIR",
    "DEFAULT_INFERENCE_PROVIDER",
    "INFERENCE_PROVIDERS",
    "LIBRARY_DIR",
    "MODELS_DIR",
    "PIXANO_DATABASE_URL",
    "PIXANO_EMBEDDINGS_AFTER_IMPORT",
    "PIXANO_EMBEDDINGS_MODEL",
    "PIXANO_STATISTICS_AFTER_IMPORT",
)

# Removed as the test session loads, before any plugin imports the application — whose module builds
# a `Settings` when imported — and before fixtures of any scope run.
# Whatever their case: pydantic reads `data_dir` as it reads DATA_DIR.
for _variable in [name for name in os.environ if name.upper() in DEPLOYMENT_VARIABLES]:
    del os.environ[_variable]

if sys.platform == "linux":
    import resource

    # A process holds open the folder of each library that it reached (`pixano.datasets.utils.lance`): one for
    # a server, and one for almost every test here.
    _most = resource.getrlimit(resource.RLIMIT_NOFILE)[1]
    resource.setrlimit(resource.RLIMIT_NOFILE, (_most, _most))


@pytest.fixture(autouse=True)
def _no_deployment_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each test starts without them, whatever an earlier test set without undoing it."""
    for name in [name for name in os.environ if name.upper() in DEPLOYMENT_VARIABLES]:
        monkeypatch.delenv(name)


pytest_plugins = [
    "pytester",
    "tests.fixtures.databases",
    "tests.fixtures.datasets.dataset_info",
    "tests.fixtures.datasets.dataset_item",
    "tests.fixtures.datasets.dataset",
    "tests.fixtures.datasets.builders.builder",
    "tests.fixtures.features.bbox",
    "tests.fixtures.features.compressed_rle",
    "tests.fixtures.features.embedding",
    "tests.fixtures.features.entity",
    "tests.fixtures.features.sequence_frame",
    "tests.fixtures.inference.client",
    "tests.fixtures.job_queue",
]
