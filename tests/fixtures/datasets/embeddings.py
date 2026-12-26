# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Embeddings that no longer match what their dataset says of them."""

from dataclasses import replace

from pixano.datasets import Dataset
from pixano.datasets.io.testing import open_dataset


def give_dimension(dataset: Dataset, space_id: str, dim: int) -> Dataset:
    """Say of an embedding space that its vectors have another dimension; the dataset, opened again."""
    spaces = dataset.description.spaces
    space = spaces.get(space_id)
    assert space is not None
    with dataset.write_lock():
        dataset._redescribe(spaces=spaces.replacing(replace(space, dim=dim)))
    return open_dataset(dataset.path)
