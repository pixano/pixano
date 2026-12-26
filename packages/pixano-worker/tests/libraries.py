# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The library of a test, known to a production database of its own."""

from functools import lru_cache
from pathlib import Path

from pixano.datasets import Dataset
from pixano.db import Catalogue, Database, default_database_url, set_up_database


@lru_cache(maxsize=None)
def _catalogue(library: Path) -> Catalogue:
    database = Database(default_database_url(library.parent / f"{library.name}-data"), create=True)
    set_up_database(database, wait_s=0)
    return Catalogue(database, library)


def catalogue_of(library: Path) -> Catalogue:
    """The catalogue of a library, once it names what the test made in its folder. Always the same for a library."""
    catalogue = _catalogue(library)
    known = {catalogue.folder_of(entry) for entry in catalogue.list_datasets()}
    for info in sorted(library.glob("*/info.json")):
        if info.parent not in known:
            with catalogue.adding(Dataset(info.parent), info.parent.name):
                pass
    return catalogue
