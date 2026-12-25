# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Shared dependencies for API routers."""

from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends, HTTPException, Query, Request

from pixano.api.settings import Settings, get_settings
from pixano.api.startup import DATABASE_NOT_CHECKED_YET, STORAGE_NOT_PREPARED_YET
from pixano.datasets import Dataset
from pixano.datasets.utils.errors import unless_library_lost


# Dataset cache (reuses the same pattern as v1 utils.py)
_dataset_cache: dict[str, Dataset] = {}


def invalidate_dataset(dataset_id: str) -> None:
    """Drop cached `Dataset` instances for the given dataset id.

    Registered as a `Dataset` cache-invalidation hook so that rebuilding or
    overwriting a dataset on disk (e.g. an import job) is picked up by the API
    without a server restart.
    """
    prefix = f"{dataset_id}:"
    for cache_key in [key for key in _dataset_cache if key.startswith(prefix)]:
        _dataset_cache.pop(cache_key, None)


Dataset.register_cache_invalidation_hook(invalidate_dataset)


def get_dataset_dep(
    dataset_id: str,
    settings: Settings = Depends(get_settings),
) -> Dataset:
    """FastAPI dependency to get a dataset by ID.

    Args:
        dataset_id: Dataset ID from the URL path.
        settings: App settings.

    Returns:
        The dataset.
    """
    cache_key = f"{dataset_id}:{settings.library_dir}"
    cached = _dataset_cache.get(cache_key)
    # A worker changes a dataset from another process, which no invalidation hook reaches: a job
    # gives the entities a new field while this one is open. Reopened then.
    if cached is not None and not cached.is_stale():
        return cached
    try:
        dataset = Dataset.find(dataset_id, settings.library_dir)
    except FileNotFoundError:
        raise HTTPException(
            status_code=404,
            detail=f"Dataset '{dataset_id}' not found.",
        )
    _dataset_cache[cache_key] = dataset
    return dataset


def database_checked_dep(request: Request) -> None:
    """FastAPI dependency of every route of the API: refuse until the production database is checked.

    Answered 503, to a read too: the server may still have to stop, and must have changed nothing. Or it has
    yet to finish its work on the storage (`pixano.api.startup`).
    """
    startup = request.app.state.database_startup
    if not startup.passed:
        detail = STORAGE_NOT_PREPARED_YET if startup.at_the_storage else DATABASE_NOT_CHECKED_YET
        raise HTTPException(status_code=503, detail=detail)


def library_dep(settings: Annotated[Settings, Depends(get_settings)]) -> Iterator[None]:
    """FastAPI dependency of a route that writes into the library: refuse while its folder is missing.

    Answered 503. Without it, the library would hold no dataset, and the answer would be a 404 that
    hides that its storage was lost. That holds until the route answers: whatever it fails with once the
    library is gone, its dataset not found included, is that the library was lost.
    """
    with unless_library_lost(settings.library_dir, required=True):
        yield


def library_to_write_dep(request: Request, settings: Annotated[Settings, Depends(get_settings)]) -> Iterator[None]:
    """`library_dep`, for a whole router: its routes that only read pass."""
    if request.method in ("GET", "HEAD", "OPTIONS"):
        yield
    else:
        yield from library_dep(settings)


# The largest offset the query engines take, 64-bit: past it, a query fails rather than skip.
MAX_OFFSET = 2**63 - 1


class PaginationParams:
    """Pagination query parameters.

    Attributes:
        limit: Maximum resources per page (1-1000, default 100).
        offset: Number of resources to skip (default 0, at most `MAX_OFFSET`).
    """

    def __init__(
        self,
        limit: Annotated[int, Query(ge=1, le=1000)] = 100,
        offset: Annotated[int, Query(ge=0, le=MAX_OFFSET)] = 0,
    ):
        self.limit = limit
        self.offset = offset


class FilterParams:
    """Common filter query parameters.

    Attributes:
        record_id: Filter by record ID.
        entity_id: Filter by entity ID.
        view_name: Filter by view name.
        source_type: Filter by source type.
        tracklet_id: Filter by tracklet ID.
        frame_index: Filter by frame index.
        where: Custom SQL where clause.
    """

    def __init__(
        self,
        record_id: str | None = None,
        entity_id: str | None = None,
        view_name: str | None = None,
        source_type: str | None = None,
        tracklet_id: str | None = None,
        frame_index: int | None = None,
        where: str | None = None,
    ):
        self.record_id = record_id
        self.entity_id = entity_id
        self.view_name = view_name
        self.source_type = source_type
        self.tracklet_id = tracklet_id
        self.frame_index = frame_index
        self.where = where


class RecordQueryParams:
    """Explorer query parameters for the record listing.

    Attributes:
        filter: Repeated ``col:op:value`` clauses, AND-composed and compiled
            server-side against the dataset's filter catalogue.
        q: Free-text search over searchable string columns.
        sort: Column to sort by (defaults to ``id`` in the compiler).
        order: Sort order, ``asc`` or ``desc``.
        where: Deprecated raw SQL where clause (kept for back-compat; a malformed
            value returns 400, not 500).
        include: Comma-separated explorer expansions (e.g. ``view_previews``).
    """

    def __init__(
        self,
        filter: Annotated[list[str] | None, Query()] = None,
        q: str | None = None,
        sort: str | None = None,
        order: str | None = None,
        where: str | None = None,
        include: str | None = None,
    ):
        self.filter = filter or []
        self.q = q
        self.sort = sort
        self.order = order
        self.where = where
        self.include = include
