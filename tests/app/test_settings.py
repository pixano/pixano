# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

import os
import subprocess
import sys
from pathlib import Path

import pytest

from pixano.api.settings import Settings, get_settings


class TestSettings:
    def test_init_path(self):
        # Test with explicit library_dir/models_dir overrides
        settings = Settings(library_dir="/home/user/library", models_dir="/home/user/models")

        assert settings.library_dir == Path("/home/user/library")
        assert settings.models_dir == Path("/home/user/models")

    def test_init_defaults(self):
        # All undefined: derived from data_dir (cwd by default)
        settings = Settings()
        assert settings.library_dir == Path.cwd() / "library"
        assert settings.models_dir == Path.cwd() / "models"

    def test_an_empty_embeddings_variable_means_its_default(self, monkeypatch: pytest.MonkeyPatch):
        """A deployment file that leaves them empty — `PIXANO_EMBEDDINGS_MODEL=` — must not stop the server."""
        monkeypatch.setenv("PIXANO_EMBEDDINGS_AFTER_IMPORT", "")
        monkeypatch.setenv("PIXANO_EMBEDDINGS_MODEL", "")

        settings = Settings()

        assert (settings.embeddings_after_import, settings.embeddings_model) == (True, None)

    def test_init_data_dir(self):
        settings = Settings(data_dir="/home/user/data")
        assert settings.data_dir == Path("/home/user/data")
        assert settings.library_dir == Path("/home/user/data/library")
        assert settings.models_dir == Path("/home/user/data/models")

    def test_init_data_dir_with_overrides(self):
        settings = Settings(
            data_dir="/home/user/data",
            library_dir="/other/library",
        )
        assert settings.data_dir == Path("/home/user/data")
        assert settings.library_dir == Path("/other/library")
        assert settings.models_dir == Path("/home/user/data/models")

    @pytest.mark.skip(reason="Not implemented")
    def test_init_s3(self): ...


def test_get_settings():
    assert get_settings() == Settings()


class TestADataDirectoryOnS3:
    """It holds no SQLite file, so the server needs a PostgreSQL database."""

    SECRET = "wJalrXUtnFEMI-bPxRfiCY"

    def _run(self, code: str) -> subprocess.CompletedProcess[str]:
        environment = {**os.environ, "DATA_DIR": "s3://bucket/data", "AWS_SECRET_KEY": self.SECRET}
        environment.pop("PIXANO_DATABASE_URL", None)
        return subprocess.run([sys.executable, "-c", code], env=environment, capture_output=True, text=True)

    def test_the_module_of_the_server_can_be_imported(self):
        """By a script that gives it other settings, or by the tests of another project."""
        done = self._run("import pixano.api.main")

        assert done.returncode == 0, done.stderr

    def test_the_server_says_why_it_does_not_start_and_no_secret(self):
        done = self._run("from pixano.api.main import create_app; create_app()")

        assert done.returncode == 1
        assert "PIXANO_DATABASE_URL" in done.stderr
        assert self.SECRET[-6:] not in done.stderr
