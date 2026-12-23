# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The tests never read, nor migrate, the deployment of the person who runs them."""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

from pixano.api.settings import Settings
from tests.conftest import DEPLOYMENT_VARIABLES
from tests.fixtures.deployment import deploy


REPOSITORY = Path(__file__).parents[1]


def test_no_setting_comes_from_the_environment() -> None:
    """Pydantic reads a setting from the variable of its alias, or else of its name."""
    read = {str(field.validation_alias or name).upper() for name, field in Settings.model_fields.items()}

    assert read <= set(DEPLOYMENT_VARIABLES)


def test_a_run_leaves_the_deployment_of_the_environment_alone(tmp_path: Path) -> None:
    deployment = tmp_path / "deployment"
    deployment.mkdir()
    # Its data directory in lower case: pydantic reads that too.
    environment = {**os.environ, "data_dir": str(deployment), "LIBRARY_DIR": str(deployment / "library")}
    test = "tests/app/test_api_v2.py::TestEmptyLibrary::test_list_datasets_returns_empty"
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", test]

    run = subprocess.run(command, cwd=REPOSITORY, env=environment, capture_output=True, text=True, timeout=120)

    assert run.returncode == 0, run.stdout + run.stderr
    assert list(deployment.iterdir()) == []


def test_a_data_directory_outside_the_temporary_one_gets_no_database(tmp_path: Path, monkeypatch) -> None:
    """The second guard: whatever a test names, only a folder made for the tests is written."""
    real = tmp_path / "deployment"
    (tmp_path / "tmp").mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "tmp"))
    settings = Settings(data_dir=real, library_dir=str(tmp_path / "library"), models_dir=tmp_path / "models")

    deploy(settings)

    assert not real.exists()
    assert str(real) not in settings.database_url
