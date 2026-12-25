# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""A storage that stops answering, where the folder that it was mounted on is still there."""

import errno
import os
from collections.abc import Callable
from pathlib import Path

import pytest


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
