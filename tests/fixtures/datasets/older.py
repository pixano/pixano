# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Datasets as Pixano made them before each one held the tables of every family (DATA-54)."""

from pathlib import Path

from pixano.datasets import Dataset, DatasetInfo
from pixano.datasets.io.testing import create_dataset, open_dataset
from pixano.schemas.table_names import FAMILIES_OF_EVERY_DATASET, canonical_table_name_for_slot


def drop_tables(dataset: Dataset, *slots: str) -> Dataset:
    """Take the tables of these slots from a dataset, and their declaration; the dataset, opened again."""
    with dataset.write_lock():
        for slot in slots:
            dataset._db_connection.drop_table(canonical_table_name_for_slot(slot))
        dataset._patch_info_json(dict.fromkeys(slots))
    return open_dataset(dataset.path)


def create_older_dataset(path: Path, info: DatasetInfo) -> Dataset:
    """Create a dataset holding the tables its description declares, and no other."""
    undeclared = [family.slot_name for family in FAMILIES_OF_EVERY_DATASET if getattr(info, family.slot_name) is None]
    return drop_tables(create_dataset(path, info), *undeclared)
