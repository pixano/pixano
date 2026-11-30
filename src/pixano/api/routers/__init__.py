# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

from fastapi import FastAPI
from fastapi.routing import APIRouter

from pixano.api.routers.bbox3ds import router as bbox3ds_router
from pixano.api.routers.bboxes import router as bboxes_router
from pixano.api.routers.classification import router as classification_router
from pixano.api.routers.conversations import router as conversations_router
from pixano.api.routers.dashboard import router as dashboard_router
from pixano.api.routers.data_io import legacy_router as legacy_import_router
from pixano.api.routers.data_io import router as data_io_router
from pixano.api.routers.datasets import router as datasets_router
from pixano.api.routers.embeddings import router as embeddings_router
from pixano.api.routers.entities import router as entities_router
from pixano.api.routers.entity_dynamic_states import router as entity_dynamic_states_router
from pixano.api.routers.explorer import router as explorer_router
from pixano.api.routers.health import router as health_router
from pixano.api.routers.inference import router as inference_router
from pixano.api.routers.jobs import router as jobs_router
from pixano.api.routers.keypoints import router as keypoints_router
from pixano.api.routers.masks import router as masks_router
from pixano.api.routers.messages import router as messages_router
from pixano.api.routers.multi_paths import router as multi_paths_router
from pixano.api.routers.overview import router as overview_router
from pixano.api.routers.records import router as records_router
from pixano.api.routers.relation import router as relation_router
from pixano.api.routers.review import router as review_router
from pixano.api.routers.statistics import dataset_router as dataset_statistics_router
from pixano.api.routers.statistics import router as statistics_router
from pixano.api.routers.text_spans import router as text_spans_router
from pixano.api.routers.timeseries import router as timeseries_router
from pixano.api.routers.tracklets import router as tracklets_router
from pixano.api.routers.ui import router as ui_router
from pixano.api.routers.views import router as views_router


RESOURCE_ROUTERS: tuple[APIRouter, ...] = (
    records_router,
    views_router,
    entities_router,
    entity_dynamic_states_router,
    tracklets_router,
    bboxes_router,
    bbox3ds_router,
    masks_router,
    multi_paths_router,
    keypoints_router,
    classification_router,
    relation_router,
    messages_router,
    conversations_router,
    text_spans_router,
    embeddings_router,
    timeseries_router,
)

API_ROUTERS: tuple[APIRouter, ...] = (
    health_router,
    data_io_router,
    legacy_import_router,
    datasets_router,
    explorer_router,
    overview_router,
    inference_router,
    jobs_router,
    review_router,
    statistics_router,
    dataset_statistics_router,
    dashboard_router,
    ui_router,
    *RESOURCE_ROUTERS,
)

API_PREFIXES: tuple[str, ...] = tuple(dict.fromkeys(router.prefix for router in API_ROUTERS if router.prefix))


def include_api_routers(app: FastAPI) -> None:
    """Attach all active API routers to the given FastAPI app."""
    for router in API_ROUTERS:
        app.include_router(router)


__all__ = ["API_PREFIXES", "API_ROUTERS", "RESOURCE_ROUTERS", "include_api_routers"]
