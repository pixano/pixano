# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""REST endpoints for a dataset's dashboard: its views, each a set of the overview's cards."""

import threading
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response

from pixano.api.routers._deps import get_dataset_dep
from pixano.api.settings import Settings, get_settings
from pixano.dashboard.views import (
    DashboardView,
    DashboardViews,
    ViewConflict,
    ViewContent,
    ViewNotFound,
    ViewRefused,
)
from pixano.datasets import Dataset


router = APIRouter(prefix="/datasets/{dataset_id}/dashboard", tags=["Dashboard"])

_stores: dict[str, DashboardViews] = {}
_stores_lock = threading.Lock()


def get_dashboard_views(settings: Annotated[Settings, Depends(get_settings)]) -> DashboardViews:
    """The dashboard views of the library the application serves, one store per library."""
    key = str(settings.library_dir)
    with _stores_lock:
        store = _stores.get(key)
        if store is None:
            store = _stores[key] = DashboardViews(settings.library_dir)
    return store


class ViewChange(ViewContent):
    """A view's new name and cards, with the version they were made from."""

    version: int


@router.get("/views", response_model=list[DashboardView], operation_id="list_dashboard_views")
def list_views(
    views: Annotated[DashboardViews, Depends(get_dashboard_views)],
    dataset: Dataset = Depends(get_dataset_dep),
) -> list[DashboardView]:
    """Return the views of the dataset's dashboard, in the order they were made."""
    return views.views_of(dataset.id)


@router.post("/views", response_model=DashboardView, status_code=201, operation_id="create_dashboard_view")
def create_view(
    content: ViewContent,
    views: Annotated[DashboardViews, Depends(get_dashboard_views)],
    dataset: Dataset = Depends(get_dataset_dep),
) -> DashboardView:
    """Add a view to the dataset's dashboard."""
    try:
        return views.create(dataset.id, content)
    except ViewRefused as refusal:
        raise HTTPException(status_code=400, detail=str(refusal)) from refusal


@router.put("/views/{view_id}", response_model=DashboardView, operation_id="replace_dashboard_view")
def replace_view(
    view_id: str,
    change: ViewChange,
    views: Annotated[DashboardViews, Depends(get_dashboard_views)],
    dataset: Dataset = Depends(get_dataset_dep),
) -> DashboardView:
    """Replace a view's name and cards."""
    content = ViewContent(name=change.name, cards=change.cards)
    try:
        return views.replace(dataset.id, view_id, content, change.version)
    except ViewNotFound as missing:
        raise HTTPException(status_code=404, detail="The dashboard has no such view.") from missing
    except ViewConflict as conflict:
        raise HTTPException(status_code=409, detail=str(conflict)) from conflict
    except ViewRefused as refusal:
        raise HTTPException(status_code=400, detail=str(refusal)) from refusal


@router.delete("/views/{view_id}", status_code=204, operation_id="delete_dashboard_view")
def delete_view(
    view_id: str,
    views: Annotated[DashboardViews, Depends(get_dashboard_views)],
    dataset: Dataset = Depends(get_dataset_dep),
) -> Response:
    """Delete a view of the dataset's dashboard."""
    try:
        views.delete(dataset.id, view_id)
    except ViewNotFound as missing:
        raise HTTPException(status_code=404, detail="The dashboard has no such view.") from missing
    return Response(status_code=204)
