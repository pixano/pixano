# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

import tempfile
from functools import lru_cache
from pathlib import Path

import pytest
from fastapi.applications import FastAPI
from fastapi.testclient import TestClient

from pixano.api.settings import Settings, get_settings
from pixano.datasets.dataset import Dataset
from pixano.inference.provider import InferenceProvider
from tests.assets.sample_data.metadata import ASSETS_DIRECTORY
from tests.fixtures.datasets.dataset import LIBRARY_DIR, copy_dataset
from tests.fixtures.deployment import deploy


MEDIA_DIR = ASSETS_DIRECTORY / "sample_data"


@pytest.fixture(scope="session")
def app_and_settings(
    dataset_image_bboxes_keypoint: Dataset,
    dataset_multi_view_tracking_and_image: Dataset,
    simple_inference_provider: InferenceProvider,
) -> tuple[FastAPI, Settings]:  # args to ensure the fixture is called before the app fixture
    settings = Settings(
        library_dir=str(LIBRARY_DIR),
        media_dir=str(MEDIA_DIR),
        inference_providers={"mock-provider": simple_inference_provider},
        default_inference_provider="mock-provider",
    )

    @lru_cache
    def get_settings_override():
        return settings

    app = deploy(settings)
    app.dependency_overrides[get_settings] = get_settings_override

    return app, settings


@pytest.fixture(scope="session")
def app_and_settings_with_client(app_and_settings: tuple[FastAPI, Settings]) -> tuple[FastAPI, Settings, TestClient]:
    return *app_and_settings, TestClient(app_and_settings[0])


@pytest.fixture()
def app_and_settings_copy(
    dataset_image_bboxes_keypoint: Dataset,
    dataset_multi_view_tracking_and_image: Dataset,
    dataset_vqa: Dataset,
    simple_inference_provider_fn_scope: InferenceProvider,
) -> tuple[FastAPI, Settings]:
    library_dir = Path(tempfile.mkdtemp())
    settings = Settings(
        library_dir=str(library_dir),
        media_dir=str(MEDIA_DIR),
        models_dir=str(library_dir),
        inference_providers={"mock-provider": simple_inference_provider_fn_scope},
        default_inference_provider="mock-provider",
    )

    for dataset in [dataset_image_bboxes_keypoint, dataset_multi_view_tracking_and_image, dataset_vqa]:
        copy_dataset(dataset, library_dir, new_id=dataset.info.name)

    @lru_cache
    def get_settings_override():
        return settings

    app = deploy(settings)
    app.dependency_overrides[get_settings] = get_settings_override

    return app, settings


@pytest.fixture()
def app_and_settings_with_client_copy(
    app_and_settings_copy: tuple[FastAPI, Settings],
) -> tuple[FastAPI, Settings, TestClient]:
    return *app_and_settings_copy, TestClient(app_and_settings_copy[0])


@pytest.fixture()
def empty_app_and_settings() -> tuple[FastAPI, Settings]:
    temp_dir = Path(tempfile.mkdtemp())
    settings = Settings(library_dir=str(temp_dir), media_dir=str(temp_dir), models_dir=str(temp_dir))

    @lru_cache
    def get_settings_override():
        return settings

    app = deploy(settings)
    app.dependency_overrides[get_settings] = get_settings_override

    return app, settings


@pytest.fixture()
def empty_app_and_settings_with_client(empty_app_and_settings):
    return *empty_app_and_settings, TestClient(empty_app_and_settings[0])
