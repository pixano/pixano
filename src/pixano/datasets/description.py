# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The description of a dataset, and the rows of the catalogue that hold it (DATA-33).

An open dataset reads its description from its `Registration`, and changes it there: no file beside the
tables says what they are.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any, Protocol

from .contents import Contents, Incarnation, ShownImage
from .dataset_features_values import DatasetFeaturesValues
from .dataset_info import DatasetInfo
from .embedding_spaces import EmbeddingSpaces


@dataclass(frozen=True)
class Description:
    """What a dataset is, as one state: a change makes another one, and never touches this one.

    Attributes:
        info: Its texts, its workspace, its views, the schema of each table and its computed statistics. The
            tables of the embedding spaces are not among its tables.
        spaces: Its embedding spaces (DATA-43).
        constraints: The values that some of its fields allow.
        revision: How many times it changed. Of one incarnation, two descriptions of one revision are the same.
    """

    info: DatasetInfo
    spaces: EmbeddingSpaces = field(default_factory=EmbeddingSpaces)
    constraints: DatasetFeaturesValues = field(default_factory=DatasetFeaturesValues)
    revision: int = 0

    def changed(self, **changes: Any) -> "Description":
        """This description with other `info`, `spaces` or `constraints`.

        The constraints of the table of a space leave with the space: another space may take the name of its table.
        """
        after = replace(self, **changes)
        gone = {space.table for space in self.spaces.spaces} - {space.table for space in after.spaces.spaces}
        return replace(after, constraints=after.constraints.without(gone)) if gone else after


class Registration(Protocol):
    """What the catalogue says of an open dataset. Each method is one transaction.

    Each one raises `DatasetReplacedError` when the dataset was replaced or deleted since it was opened: the
    catalogue names another incarnation, or none.
    """

    @property
    def incarnation(self) -> Incarnation:
        """Which dataset was opened."""

    def read(self) -> tuple[Description, int]:
        """The description as it now is, and the revision of the rows of the tables (`update`)."""

    def begin_write(self, revision: int) -> tuple[Sequence[ShownImage], Description | None]:
        """What a write begins from.

        Args:
            revision: That of the description which the writer holds.

        Returns:
            The images that the preview shows, and the description if it is at another revision.
        """

    def change(self, before: Description, after: Description) -> Description:
        """Make one description of another: all of it, or nothing.

        Args:
            before: What the writer holds. Only what differs from it is written.
            after: What it is to be.

        Returns:
            The description, at its new revision.

        Raises:
            DatasetBusyError: Another process changed the description meanwhile. Nothing is written.
        """

    def update(self, contents: Callable[[], Contents]) -> int:
        """Say that a write changed the tables, for those who hold the dataset open to read them again.

        Args:
            contents: Counts the records and makes the preview, for whom they matter: what the write changed of
                what the library shows beside the description.

        Returns:
            The new revision of the rows of the tables.
        """


class Draft:
    """The registration of a dataset that is being built, which the catalogue does not name yet.

    Its description is only in memory: `pixano.db.Catalogue.adding` writes it with the row of the dataset.
    """

    def __init__(self, description: Description) -> None:
        """Begin with the description that the dataset is created with."""
        self._description = description

    @property
    def incarnation(self) -> Incarnation:
        """The one that it is to be."""
        info = self._description.info
        return Incarnation(info.id, _moment(info.creation_date))

    def read(self) -> tuple[Description, int]:
        """The description so far."""
        return self._description, 0

    def begin_write(self, revision: int) -> tuple[Sequence[ShownImage], Description | None]:
        """Nothing is shown of it yet, and nobody else changes it."""
        return (), None

    def change(self, before: Description, after: Description) -> Description:
        """Keep the new description."""
        self._description = replace(after, revision=before.revision + 1)
        return self._description

    def update(self, contents: Callable[[], Contents]) -> int:
        """Nothing is shown of it yet: `adding` counts its records and makes its preview, once."""
        return 0


def _moment(written: str) -> datetime:
    """Read a date of RFC 3339 (DATA-10), whose `Z` Python reads from its version 3.11 only."""
    return datetime.fromisoformat(written.removesuffix("Z") + "+00:00" if written.endswith("Z") else written)
