# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from s3path import S3Path

from pixano.api.models import DatasetCreate, DatasetInfoResponse, DatasetResponse
from pixano.api.routers._deps import catalogue_dep, get_dataset_dep, library_dep
from pixano.datasets.creation import create_dataset_of_images
from pixano.datasets.dataset_info import BOOKMARK_TYPES
from pixano.datasets.dataset_stat import SplitStatusCount
from pixano.datasets.utils.errors import DatasetNotFoundError
from pixano.datasets.utils.names import checked_name, checked_text
from pixano.db import Catalogue, ListedDataset
from pixano.schemas.schema_group import SchemaGroup


logger = logging.getLogger(__name__)

router = APIRouter(prefix="/datasets", tags=["Datasets"])

# Of the name that a person gives a dataset (API-96). An import has no such limit.
MAX_NAME_LENGTH = 128


def _described(catalogue: Catalogue, id: str) -> ListedDataset:
    listed = catalogue.describe(id)
    if listed is None:
        raise DatasetNotFoundError(id)
    return listed


@router.get("", response_model=list[DatasetInfoResponse], operation_id="list_datasets_info")
def get_datasets_info(
    catalogue: Annotated[Catalogue, Depends(catalogue_dep)],
) -> list[DatasetInfoResponse]:
    """List the datasets of the library, by name.

    Args:
        catalogue: The catalogue of the library.

    Returns:
        What the library shows of each dataset. One that this release cannot describe is left out.
    """
    return [DatasetInfoResponse.from_catalogue(listed) for listed in catalogue.list_datasets()]


@router.post(
    "",
    status_code=201,
    response_model=DatasetInfoResponse,
    operation_id="create_dataset",
    dependencies=[Depends(library_dep)],
)
def create_dataset(
    request: DatasetCreate,
    catalogue: Annotated[Catalogue, Depends(catalogue_dep)],
) -> DatasetInfoResponse:
    """Make an empty dataset of images. An `add` import then fills it.

    Args:
        request: Its name, what it holds, and what a person says of it from the start.
        catalogue: The catalogue of the library.

    Returns:
        What `GET /datasets/{id}/info` answers of it. A name that is taken is answered 409 (`name_taken`), and
        so is an attribute whose name is (`attribute_name_taken`).
    """
    if isinstance(catalogue.library_dir, S3Path):
        raise HTTPException(
            status_code=400, detail="A new dataset needs a local library (S3 libraries are read-only)."
        )
    # Refused with a sentence, without the text itself: one that has no UTF-8 form can be in no answer.
    for field, check in (("name", checked_name), ("description", checked_text)):
        try:
            check(getattr(request, field))
        except ValueError as error:
            raise HTTPException(status_code=422, detail=f"The {field} {error}.") from None
    if len(request.name) > MAX_NAME_LENGTH:
        raise HTTPException(status_code=422, detail=f"The name must be {MAX_NAME_LENGTH} characters at most.")
    id = create_dataset_of_images(catalogue, request.name, request.description, request.attributes)
    return DatasetInfoResponse.from_catalogue(_described(catalogue, id))


@router.get("/{id}/info", response_model=DatasetInfoResponse, operation_id="get_dataset_info")
def get_dataset_info(
    id: str,
    catalogue: Annotated[Catalogue, Depends(catalogue_dep)],
) -> DatasetInfoResponse:
    """Load a single dataset information.

    Args:
        id: Dataset ID to load info from.
        catalogue: The catalogue of the library.

    Returns:
        The dataset info.
    """
    return DatasetInfoResponse.from_catalogue(_described(catalogue, id))


@router.get("/{id}/stats", response_model=dict[str, dict[str, int]], operation_id="get_dataset_stats")
def get_dataset_stats(
    id: str,
    catalogue: Annotated[Catalogue, Depends(catalogue_dep)],
) -> dict[str, dict[str, int]]:
    """Get aggregate row counts per table, grouped by schema group.

    This is a lightweight endpoint that only calls count_rows() per table,
    avoiding any record-level data materialization.

    Args:
        id: Dataset ID.
        catalogue: The catalogue of the library.

    Returns:
        Dict of group_name -> {table_name: count}, without the tables that hold no row (API-13). A table
        that cannot be counted counts 0.
    """
    dataset = get_dataset_dep(id, catalogue)
    result: dict[str, dict[str, int]] = {}
    for group, tables in dataset.info.groups.items():
        # The statistics tables are no table a client reads rows of (backend-processing §22.3).
        if group in (SchemaGroup.RECORD, SchemaGroup.STATISTICS):
            continue
        group_counts: dict[str, int] = {}
        for table_name in tables:
            try:
                # Not a handle the dataset keeps: it would hide what another process writes from every later read.
                count = dataset.open_latest_table(table_name).count_rows()
            except Exception as e:
                logger.warning("Failed to count rows for table '%s' in dataset '%s': %s", table_name, id, e)
                group_counts[table_name] = 0
            else:
                if count:
                    group_counts[table_name] = count
        if group_counts:
            result[group.value] = group_counts
    return result


@router.get("/info/{id}/splits", response_model=list[SplitStatusCount], operation_id="get_dataset_splits")
def get_dataset_splits(
    id: str,
    catalogue: Annotated[Catalogue, Depends(catalogue_dep)],
) -> list[SplitStatusCount]:
    """Get split/status record counts for a dataset.

    Args:
        id: Dataset ID.
        catalogue: The catalogue of the library.

    Returns:
        List of split-status-count entries.
    """
    return get_dataset_dep(id, catalogue).get_splits_count()


@router.get("/{id}", response_model=DatasetResponse, operation_id="get_dataset")
def get_dataset(
    id: str,
    catalogue: Annotated[Catalogue, Depends(catalogue_dep)],
) -> DatasetResponse:
    """Load dataset from ID.

    Args:
        id: Dataset ID to load.
        catalogue: The catalogue of the library.

    Returns:
        Dataset model.
    """
    return DatasetResponse.from_dataset(get_dataset_dep(id, catalogue), _described(catalogue, id))


@router.patch("/info/{id}/bookmark", response_model=DatasetInfoResponse, operation_id="toggle_dataset_bookmark")
def toggle_dataset_bookmark(
    id: str,
    bookmark: str,
    catalogue: Annotated[Catalogue, Depends(catalogue_dep)],
) -> DatasetInfoResponse:
    """Toggle a bookmark on a dataset.

    If the bookmark is already present it is removed; otherwise it is added. A dataset that an import or a job
    is writing takes it too.

    Args:
        id: Dataset ID.
        bookmark: Bookmark type (must be one of TODO, NEW, FAVORITE).
        catalogue: The catalogue of the library.

    Returns:
        Updated dataset info.
    """
    if bookmark not in BOOKMARK_TYPES:
        raise HTTPException(
            status_code=422,
            detail=f"Invalid bookmark type '{bookmark}'. Must be one of {BOOKMARK_TYPES}.",
        )
    # What can fail comes first: asked for again after an error, a bookmark that was kept would be removed.
    description = DatasetInfoResponse.from_catalogue(_described(catalogue, id))
    return description.model_copy(update={"bookmarks": catalogue.toggle_bookmark(id, bookmark)})
