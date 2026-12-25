# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

from pathlib import Path

import pytest

from pixano.datasets.utils.errors import (
    DatasetReplacedError,
    LibraryMissingError,
    make_folder,
    unless_library_lost,
)


@pytest.fixture
def library(tmp_path: Path) -> Path:
    library = tmp_path / "library"
    library.mkdir()
    return library


class TestUnlessLibraryLost:
    """What a write fails with, when its library goes meanwhile (ARCH-63)."""

    @pytest.mark.parametrize("another", [False, True], ids=["none in its place", "another in its place"])
    def test_a_library_that_went_is_the_reason(self, library: Path, another: bool) -> None:
        """Another one can be there by the time that the failure is told."""
        with pytest.raises(LibraryMissingError, match="lost or unmounted while it was in use"):
            with unless_library_lost(library):
                library.rename(library.with_name("first"))
                if another:
                    library.mkdir()
                raise FileNotFoundError("ds/info.json")

    def test_a_dataset_that_was_replaced_with_it_says_so(self, library: Path) -> None:
        """The answer to it is to open the dataset that is there (API-34)."""
        with pytest.raises(DatasetReplacedError), unless_library_lost(library):
            library.rename(library.with_name("first"))
            library.mkdir()
            raise DatasetReplacedError("replaced")

    def test_any_other_failure_is_told_as_it_is(self, library: Path) -> None:
        with pytest.raises(ValueError, match="no box"), unless_library_lost(library):
            (library / "ds").mkdir()
            raise ValueError("no box")


@pytest.mark.parametrize("which", ["the folder", "the library"])
def test_a_link_that_leads_to_itself_is_an_error_like_another(tmp_path: Path, library: Path, which: str) -> None:
    """`Path.resolve` fails with a `RuntimeError` there, below Python 3.13."""
    loop = tmp_path / "loop"
    loop.symlink_to(loop)

    if which == "the folder":
        with pytest.raises(OSError):
            make_folder(loop / "models", never=library)
    else:
        make_folder(tmp_path / "models", never=loop)
        assert (tmp_path / "models").is_dir()
