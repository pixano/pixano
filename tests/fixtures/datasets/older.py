# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Datasets that lack what every dataset made today has, or that another release made."""

from pathlib import Path

from sqlalchemy import update

from pixano.datasets import Dataset
from pixano.datasets.io.testing import catalogue_of, open_dataset
from pixano.db.tables import IncarnationRow
from pixano.schemas.table_names import canonical_table_name_for_slot


def drop_tables(dataset: Dataset, *slots: str) -> Dataset:
    """Take the tables of these slots from a dataset, and their declaration; the dataset, opened again."""
    names = {canonical_table_name_for_slot(slot) for slot in slots}
    with dataset.write_lock():
        for name in names:
            dataset._db_connection.drop_table(name)
        info = dataset.description.info
        kept = {name: schema for name, schema in info.tables.items() if name not in names}
        dataset._redescribe(info=info.model_copy(update={**dict.fromkeys(slots), "tables": kept}))
    return open_dataset(dataset.path)


def give_layout_version(path: Path, version: int) -> None:
    """Say of the dataset of this folder that its layout is of another version."""
    with catalogue_of(path.parent)._database.write() as connection:
        changed = connection.execute(
            update(IncarnationRow).where(IncarnationRow.rel_path == path.name).values(spec_version=version)
        )
        assert changed.rowcount == 1
