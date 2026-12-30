# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""What the API says of an error of the storage."""

import logging

from pixano.datasets import Dataset


logger = logging.getLogger(__name__)

UNREADABLE = "The files of the dataset cannot be read."


def said_to_a_client(error: Exception, dataset: Dataset) -> str:
    """What an error says, unless it names a file of the dataset: a client gets no path of the server (API-100).

    LanceDB answers with one type of error for a clause that is malformed, which the client is to read about, and
    for a file that is missing or damaged, whose path is for the log.

    Args:
        error: What LanceDB raised.
        dataset: The dataset that was read.
    """
    if f"{dataset.path.name}/{dataset._DB_PATH}" not in str(error):  # noqa: SLF001
        return str(error)
    logger.error("the files of the dataset %s cannot be read: %s", dataset.id, error)
    return UNREADABLE
