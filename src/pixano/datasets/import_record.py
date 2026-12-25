# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""What an import leaves in the catalogue, beside the description of the dataset that it filled."""

from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class ImportRecord:
    """Where rows of a dataset came from (IO-60), and what undoes them (IO-54).

    An `add` import writes it before its first row, then again when it ends. A `create` or an `overwrite`
    writes it with the row of its dataset.

    Attributes:
        job_id: The job of the import.
        format: The format of the source.
        importer_version: The version of its importer.
        spec_fingerprint: The import spec.
        plan_fingerprint: The plan that was reviewed.
        named_namespace: The id namespace that the import spec names. Empty when it names none.
        id_namespace: The one that the ids of the rows were made in.
        table_counts: The rows that it wrote, by table. None until it ends.
        versions_before: The version of each table before its first row. None when nothing can undo the
            import: it made the dataset, or it was rolled back.
        versions_after: The version of each table at its end.
        revision_after: The revision of the description at its end (`pixano.datasets.description.Description`).
        resumed: Whether it was cut off, then resumed. Other rows may then be among its own.
    """

    job_id: str
    format: str
    importer_version: str
    spec_fingerprint: str
    plan_fingerprint: str
    named_namespace: str
    id_namespace: str
    table_counts: Mapping[str, int] | None = None
    versions_before: Mapping[str, int] | None = None
    versions_after: Mapping[str, int] | None = None
    revision_after: int | None = None
    resumed: bool = False
