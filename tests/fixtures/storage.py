# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The storage under a dataset: what LanceDB keeps in it, and one that stops answering."""

import errno
import os
from collections.abc import Callable
from pathlib import Path

import lancedb
import pytest


def count_stored(folder: Path, table: str) -> int:
    """The rows of a table in the folder of a dataset, whether a library holds it or an import still builds it."""
    return lancedb.connect(folder / "db").open_table(table).count_rows()


def cut(monkeypatch: pytest.MonkeyPatch, folder: Path) -> None:
    """Have the system say of everything there what it says of a network mount that died.

    It cannot even say whether it is a folder, which `Path.is_dir` raises, and does not take for a no.
    """

    def dead(look: Callable) -> Callable:
        def looking(path: object, *args: object, **options: object) -> object:
            if isinstance(path, (str, Path)) and Path(path).is_relative_to(folder):
                raise OSError(errno.ENOTCONN, "Transport endpoint is not connected", str(path))
            return look(path, *args, **options)

        return looking

    monkeypatch.setattr(os, "stat", dead(os.stat))
    monkeypatch.setattr(os, "open", dead(os.open))
    monkeypatch.setattr(Path, "stat", dead(Path.stat))  # Python 3.10 does not call `os.stat` by its name
