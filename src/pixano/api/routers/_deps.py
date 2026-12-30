# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Shared dependencies for API routers."""

from collections.abc import Iterator
from typing import Annotated
from weakref import WeakKeyDictionary

from fastapi import Depends, HTTPException, Query, Request

from pixano.api.settings import Settings, get_settings
from pixano.api.startup import DATABASE_NOT_CHECKED_YET, STORAGE_NOT_PREPARED_YET
from pixano.datasets import Dataset
from pixano.datasets.utils.errors import DatasetNotFoundError, unless_library_lost
from pixano.db import Catalogue


# The datasets that are open, by their ID, for the catalogue that found them: of two apps in one process, each has
# its own. They go with it, and so do its connections.
_dataset_cache: WeakKeyDictionary[Catalogue, dict[str, Dataset]] = WeakKeyDictionary()


def invalidate_dataset(dataset_id: str) -> None:
    """Drop cached `Dataset` instances for the given dataset id.

    Registered as a `Dataset` cache-invalidation hook so that what a job of this process
    changed (an import, say) is picked up by the API at once.
    """
    for reference in _dataset_cache.keyrefs():  # a list of its own: another thread may add an app meanwhile
        catalogue = reference()
        if catalogue is not None:
            _dataset_cache.get(catalogue, {}).pop(dataset_id, None)


Dataset.register_cache_invalidation_hook(invalidate_dataset)


async def catalogue_dep(request: Request) -> Catalogue:
    """FastAPI dependency to get the catalogue of the library. Asynchronous: it waits for no thread."""
    return request.app.state.catalogue


def get_dataset_dep(
    dataset_id: str,
    catalogue: Annotated[Catalogue, Depends(catalogue_dep)],
) -> Dataset:
    """FastAPI dependency to get a dataset by ID.

    The catalogue is asked each time, in one query: it alone says whether the dataset is there, which
    incarnation of it is the current one, and at which revision its description is (DATA-32, DATA-67). A worker
    changes them from another process, which no invalidation hook reaches (API-2).

    Args:
        dataset_id: Dataset ID from the URL path.
        catalogue: The catalogue of the library.

    Returns:
        The dataset.

    Raises:
        DatasetNotFoundError: The library holds no dataset of this ID. Answered 404.
        DatasetSpecVersionError: The dataset is of another layout version than this release's. Answered 409.
    """
    opened = _dataset_cache.setdefault(catalogue, {})
    try:
        dataset = catalogue.current(dataset_id, opened.get(dataset_id))
    except DatasetNotFoundError:
        opened.pop(dataset_id, None)
        raise
    opened[dataset_id] = dataset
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

    Answered 503. That holds until the route answers: whatever it fails with once the library is gone is
    that the library was lost.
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
