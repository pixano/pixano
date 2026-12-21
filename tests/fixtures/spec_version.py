# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Datasets of another layout version than this release's, which no route, command or import opens (DATA-65)."""

import json
from pathlib import Path

import pytest

from pixano.datasets import Dataset


# An older layout, a newer one, and none: a dataset written before `spec_version` existed reads as 1.
OTHER_SPEC_VERSIONS = [
    pytest.param(Dataset._CURRENT_SPEC_VERSION - 1, id="older"),
    pytest.param(Dataset._CURRENT_SPEC_VERSION + 1, id="newer"),
    pytest.param(None, id="none"),
]

# The same, each with a description that this release reads, and a newer layout whose description it cannot
# read: a record class of a later release, say. Only its version reads (`DatasetInfo.read_spec_version`).
OTHER_LAYOUTS = [
    pytest.param(Dataset._CURRENT_SPEC_VERSION - 1, True, id="older"),
    pytest.param(Dataset._CURRENT_SPEC_VERSION + 1, True, id="newer"),
    pytest.param(None, True, id="none"),
    pytest.param(Dataset._CURRENT_SPEC_VERSION + 1, False, id="newer-unreadable"),
]


def set_spec_version(dataset_dir: Path, spec_version: int | None, readable: bool = True) -> None:
    """Give a dataset the layout version that another release wrote, or none, in its `info.json`.

    Not `readable`, the dataset's record is a class of a later release, which this release cannot read.
    """
    info_file = dataset_dir / "info.json"
    info_json = json.loads(info_file.read_text(encoding="utf-8"))
    if spec_version is None:
        info_json.pop("spec_version")
    else:
        info_json["spec_version"] = spec_version
    if not readable:
        info_json["record"] = {"base": "RecordOfALaterRelease", "fields": {}}
    info_file.write_text(json.dumps(info_json, indent=4), encoding="utf-8")


def refusal(dataset_dir: Path, spec_version: int | None) -> str:
    """The error that refuses the dataset: it names both versions, and says to import it again."""
    found = 1 if spec_version is None else spec_version
    return (
        f"Dataset '{dataset_dir.name}' is at layout version {found}, and this release of Pixano opens only "
        f"version {Dataset._CURRENT_SPEC_VERSION}. Import it again with this release: from its source, or from a "
        f"pixano_jsonl export made by a release of Pixano that opens version {found}."
    )


def files_of(folder: Path) -> dict[str, tuple[bytes, int] | int]:
    """Every file and folder under `folder`, hidden ones included: a file's bytes and time of change, a folder's time.

    A lock taken writes its file even when it is there already, so a lock file that keeps its time
    was not taken.
    """
    return {
        str(path.relative_to(folder)): (path.read_bytes(), path.stat().st_mtime_ns)
        if path.is_file()
        else path.stat().st_mtime_ns
        for path in sorted(folder.rglob("*"))
    }
