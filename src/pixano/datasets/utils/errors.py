# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================


class DatasetPaginationError(ValueError):
    """Error raised when paginating a dataset."""

    pass


class DatasetAccessError(ValueError):
    """Error raised when accessing a dataset."""

    pass


class DatasetWriteError(ValueError):
    """Error raised when writing to a dataset."""

    pass


class DatasetIntegrityError(ValueError):
    """Error raised when dataset integrity is compromised.

    Attributes:
        rows: The rows that broke it, as `(table, row id)` pairs, when the check that raised it names
            them. An importer's caller uses them to say where each row came from in its source. A row
            with no id has an empty id. For a broken foreign key in an Arrow batch, the second element
            is the missing referenced id, not the id of the row that names it.
    """

    def __init__(self, message: str = "", rows: tuple[tuple[str, str], ...] = ()):
        """Initialize the error with its message and the rows that broke the dataset's integrity."""
        super().__init__(message)
        self.rows = rows


class DatasetBusyError(Exception):
    """A dataset mutation cannot proceed while another writer holds its lock."""

    code = "dataset_busy"


class DatasetReplacedError(DatasetBusyError):
    """A cached dataset was replaced and must be reopened before writing."""

    code = "dataset_replaced"
