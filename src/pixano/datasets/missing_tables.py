# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The tables an older library lacks, created when the app starts (DATA-54)."""

import json
import logging
import os
from pathlib import Path
from typing import Any

from s3path import S3Path

from pixano.schemas.table_names import FAMILIES_OF_EVERY_DATASET
from pixano.statistics.registry import StatisticRegistry

from .dataset import Dataset
from .locking import dataset_mutation_lock


logger = logging.getLogger(__name__)


def create_missing_tables(library_dir: Path | S3Path) -> None:
    """Create the tables the datasets of a library lack, and the library's own table of statistics.

    A dataset that lacks none is not touched, and neither is one this process may not write: a
    read-only one, one of another layout, one another writer holds. An error on a dataset is logged
    and keeps no other from its tables. Nothing is created on S3, where no lock keeps another writer
    out.

    Args:
        library_dir: The library's folder.
    """
    if isinstance(library_dir, S3Path) or not os.access(library_dir, os.W_OK):
        return
    for info_file in sorted(library_dir.glob("*/info.json")):
        if info_file.parent.name.startswith("."):
            continue
        try:
            info = json.loads(info_file.read_text(encoding="utf-8"))
            if _lacks_tables(info) and _may_write(info_file.parent, info):
                # A job's write is short: wait for its end, rather than leave the dataset to the next start.
                with dataset_mutation_lock(info_file.parent, timeout=1):
                    Dataset(info_file.parent).create_missing_tables()
        except Exception as error:
            logger.warning("%s: the tables it lacks were not created: %s", info_file.parent, error)
    StatisticRegistry(library_dir).ensure_table()


def _lacks_tables(info: dict[str, Any]) -> bool:
    return any(info.get(family.slot_name) is None for family in FAMILIES_OF_EVERY_DATASET)


def _may_write(path: Path, info: dict[str, Any]) -> bool:
    """Whether a dataset is of the current layout, in folders this process may write.

    Opening a dataset of an older layout would migrate it: it gets its tables at the first start after
    the app opened it. The tables of a newer layout may hold columns this build does not know. A
    dataset of Pixano 0.6 says it is of the current layout once it was opened, but it declares no
    records, and `DatasetInfo` refuses tables without them.
    """
    return (
        info.get("spec_version") == Dataset._CURRENT_SPEC_VERSION
        and info.get("record") is not None
        and os.access(path, os.W_OK)
        and os.access(path / Dataset._DB_PATH, os.W_OK)
    )
