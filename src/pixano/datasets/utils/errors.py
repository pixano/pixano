# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

from pathlib import Path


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
    """Error raised when dataset integrity is compromised."""

    pass


class DatasetBusyError(Exception):
    """A dataset mutation cannot proceed while another writer holds its lock."""

    code = "dataset_busy"


class DatasetReplacedError(DatasetBusyError):
    """A cached dataset was replaced and must be reopened before writing."""

    code = "dataset_replaced"


class DatasetSpecVersionError(Exception):
    """A dataset's layout is of another version than this release's, so this release does not open it (DATA-65).

    Not a `ValueError`: a route that answers a `ValueError` as a bad request would answer this one
    so, and the request is not at fault.

    Attributes:
        path: Path to the dataset.
        spec_version: The version of the dataset's layout.
        expected: The version of this release's layout.
    """

    def __init__(self, path: Path, spec_version: int, expected: int):
        """Initialize the error.

        Args:
            path: Path to the dataset.
            spec_version: The version of the dataset's layout.
            expected: The version of this release's layout.
        """
        self.path = path
        self.spec_version = spec_version
        self.expected = expected
        super().__init__(
            f"Dataset '{path.name}' is at layout version {spec_version}, and this release of Pixano opens only "
            f"version {expected}. Import it again with this release: from its source, or from a pixano_jsonl "
            f"export made by a release of Pixano that opens version {spec_version}."
        )
