# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

from pathlib import Path

import pytest

from pixano.datasets.utils.errors import DatasetReplacedError, LibraryMissingError, unless_library_lost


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
