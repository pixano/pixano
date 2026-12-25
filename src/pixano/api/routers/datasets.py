# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

import logging
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException

from pixano.api.models import DatasetInfoResponse, DatasetResponse
from pixano.api.routers._deps import get_dataset_dep
from pixano.api.settings import Settings, get_settings
from pixano.datasets import Dataset, DatasetInfo
from pixano.datasets.dataset_info import BOOKMARK_TYPES
from pixano.datasets.dataset_stat import SplitStatusCount
from pixano.datasets.locking import dataset_mutation_lock, mark_dataset_mutated
from pixano.schemas.schema_group import SchemaGroup


logger = logging.getLogger(__name__)

router = APIRouter(prefix="/datasets", tags=["Datasets"])


@router.get("", response_model=list[DatasetInfoResponse], operation_id="list_datasets_info")
def get_datasets_info(
    settings: Annotated[Settings, Depends(get_settings)],
) -> list[DatasetInfoResponse]:
    """Load a list of dataset information.

    Args:
        settings: App settings.

    Returns:
        List of dataset info.
    """
    try:
        infos_and_paths: list[tuple[DatasetInfo, Path]] = DatasetInfo.load_directory(
            directory=settings.library_dir,
            return_path=True,
        )
    except FileNotFoundError:
        return []

    result = []
    for info, path in infos_and_paths:
        try:
            result.append(DatasetInfoResponse.from_dataset_info(info, path))
        except Exception:
            logger.warning(f"Failed to load dataset info for {path}, skipping.")
            continue

    return result


@router.get("/{id}/info", response_model=DatasetInfoResponse, operation_id="get_dataset_info")
def get_dataset_info(
    id: str,
    settings: Annotated[Settings, Depends(get_settings)],
) -> DatasetInfoResponse:
    """Load a single dataset information.

    Args:
        id: Dataset ID to load info from.
        settings: App settings.

    Returns:
        The dataset info.
    """
    try:
        info, path = DatasetInfo.load_id(id, settings.library_dir, return_path=True)
        return DatasetInfoResponse.from_dataset_info(info, path)
    except FileNotFoundError:
        raise HTTPException(
            status_code=404,
            detail=f"Dataset {id} not found in {settings.library_dir.absolute()}.",
        )


@router.get("/{id}/stats", response_model=dict[str, dict[str, int]], operation_id="get_dataset_stats")
def get_dataset_stats(
    id: str,
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict[str, dict[str, int]]:
    """Get aggregate row counts per table, grouped by schema group.

    This is a lightweight endpoint that only calls count_rows() per table,
    avoiding any record-level data materialization.

    Args:
        id: Dataset ID.
        settings: App settings.

    Returns:
        Dict of group_name -> {table_name: count}, without the tables that hold no row (API-13). A table
        that cannot be counted counts 0.
    """
    dataset = get_dataset_dep(id, settings)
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
    settings: Annotated[Settings, Depends(get_settings)],
) -> list[SplitStatusCount]:
    """Get split/status record counts for a dataset.

    Args:
        id: Dataset ID.
        settings: App settings.

    Returns:
        List of split-status-count entries.
    """
    try:
        dataset = Dataset.find(id, settings.library_dir)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=f"Dataset '{id}' not found.") from exc
    return dataset.get_splits_count()


@router.get("/{id}", response_model=DatasetResponse, operation_id="get_dataset")
def get_dataset(
    id: str,
    settings: Annotated[Settings, Depends(get_settings)],
) -> DatasetResponse:
    """Load dataset from ID.

    Args:
        id: Dataset ID to load.
        settings: App settings.

    Returns:
        Dataset model.
    """
    dataset = get_dataset_dep(id, settings)
    return DatasetResponse.from_dataset(dataset)


@router.patch("/info/{id}/bookmark", response_model=DatasetInfoResponse, operation_id="toggle_dataset_bookmark")
def toggle_dataset_bookmark(
    id: str,
    bookmark: str,
    settings: Annotated[Settings, Depends(get_settings)],
) -> DatasetInfoResponse:
    """Toggle a bookmark on a dataset.

    If the bookmark is already present it is removed; otherwise it is added.

    Args:
        id: Dataset ID.
        bookmark: Bookmark type (must be one of TODO, NEW, FAVORITE).
        settings: App settings.

    Returns:
        Updated dataset info.
    """
    if bookmark not in BOOKMARK_TYPES:
        raise HTTPException(
            status_code=422,
            detail=f"Invalid bookmark type '{bookmark}'. Must be one of {BOOKMARK_TYPES}.",
        )

    try:
        info, path = DatasetInfo.load_id(id, settings.library_dir, return_path=True)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=f"Dataset '{id}' not found.") from exc

    with dataset_mutation_lock(path):
        info = DatasetInfo.from_json(path / "info.json")
        if bookmark in info.bookmarks:
            info.bookmarks.remove(bookmark)
        else:
            info.bookmarks.append(bookmark)
        mark_dataset_mutated(path)
        info.to_json(path / "info.json")
        Dataset.invalidate_caches(info.id)

    return DatasetInfoResponse.from_dataset_info(info, path)
