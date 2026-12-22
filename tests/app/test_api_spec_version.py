# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""A route that meets a dataset of another layout version answers 409 and writes nothing; the list of
datasets leaves it out and the log says why (DATA-65, API-4). The other datasets are served as before."""

import logging
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

from pixano.api.main import create_app
from pixano.api.settings import Settings, get_settings
from pixano.datasets import Dataset, DatasetInfo
from pixano.inference.provider import InferenceProvider
from pixano.inference.types import ServerInfo
from pixano.schemas import Image, Record
from tests.fixtures.spec_version import OTHER_LAYOUTS, files_of, refusal, set_spec_version


def _provider() -> MagicMock:
    """An inference server serving a segmentation model, which no refused request reaches."""
    provider = MagicMock(spec=InferenceProvider)
    provider.name = "pixano-inference@127.0.0.1:7463"
    provider.url = "http://127.0.0.1:7463"
    provider.get_server_info = AsyncMock(
        return_value=ServerInfo(version="1.2.3", models=["sam2"], models_to_task={"sam2": "image_mask_generation"})
    )
    provider.image_mask_generation = AsyncMock()
    return provider


def _client(library: Path, provider: MagicMock) -> TestClient:
    settings = Settings(
        library_dir=str(library),
        inference_providers={provider.name: provider},
        default_inference_provider=provider.name,
    )
    app = create_app(settings)
    app.dependency_overrides[get_settings] = lambda: settings
    return TestClient(app)


# The ID of each dataset: its folder's name, as a test names it, or one that no folder is named after, as a
# real ID, which the routes find by a scan of the library.
IDS = {"by-folder": {"current": "current", "other": "other"}, "by-scan": {"current": "id-c", "other": "id-o"}}


@pytest.fixture(params=list(IDS))
def ids(request: pytest.FixtureRequest) -> dict[str, str]:
    return IDS[request.param]


@pytest.fixture()
def library(tmp_path: Path, ids: dict[str, str]) -> Path:
    """Two datasets of this release's layout: `current`, and `other`, which a test gives another version."""
    library = tmp_path / "data" / "library"
    for name in ("current", "other"):
        dataset = Dataset.create(
            library / name, DatasetInfo(id=ids[name], name=name, record=Record, views={"image": Image})
        )
        dataset.add_records(
            {
                "records": Record(id="r1"),
                "images": Image(id="img1", record_id="r1", logical_name="image", uri="a.png", width=8, height=8),
            }
        )
    return library


ROUTES = [
    pytest.param("GET", "/datasets/{id}", None, id="dataset"),
    pytest.param("GET", "/datasets/{id}/info", None, id="info"),
    pytest.param("GET", "/datasets/{id}/stats", None, id="stats"),
    pytest.param("GET", "/datasets/info/{id}/splits", None, id="splits"),
    pytest.param("PATCH", "/datasets/info/{id}/bookmark?bookmark=TODO", None, id="bookmark"),
    pytest.param("GET", "/datasets/{id}/records", None, id="records"),
    pytest.param(
        "POST",
        "/inference/image_mask_generation",
        {"model": "sam2", "dataset_id": "{id}", "view_id": "img1"},
        id="inference",
    ),
]


def _request(client: TestClient, method: str, route: str, body: dict | None, dataset_id: str):
    if body is not None:
        body = {key: value.format(id=dataset_id) for key, value in body.items()}
    return client.request(method, route.format(id=dataset_id), json=body)


@pytest.mark.parametrize("spec_version,readable", OTHER_LAYOUTS)
@pytest.mark.parametrize("method,route,body", ROUTES)
def test_a_route_answers_409_writes_nothing_and_serves_the_others(
    library: Path,
    ids: dict[str, str],
    spec_version: int | None,
    readable: bool,
    method: str,
    route: str,
    body: dict | None,
):
    set_spec_version(library / "other", spec_version, readable)
    provider = _provider()
    client = _client(library, provider)
    before = files_of(library)

    response = _request(client, method, route, body, ids["other"])

    assert response.status_code == 409, response.text
    assert response.json() == {"detail": refusal(library / "other", spec_version)}
    # The lock files and the previews included.
    assert files_of(library) == before
    provider.image_mask_generation.assert_not_called()
    served = _request(client, method, route, body, ids["current"])
    if method == "POST":
        # Opened: the inference goes on to the view, which holds no image to segment.
        assert served.status_code == 400 and "not found in dataset" in served.json()["detail"]
    else:
        assert served.status_code == 200, served.text


@pytest.mark.parametrize("spec_version,readable", OTHER_LAYOUTS)
def test_the_list_leaves_it_out_keeps_the_others_and_says_why_in_the_log(
    library: Path, ids: dict[str, str], spec_version: int | None, readable: bool, caplog: pytest.LogCaptureFixture
):
    set_spec_version(library / "other", spec_version, readable)
    client = _client(library, _provider())
    before = files_of(library)

    with caplog.at_level(logging.WARNING):
        response = client.get("/datasets")

    assert response.status_code == 200
    assert [info["id"] for info in response.json()] == [ids["current"]]
    warnings = [record.getMessage() for record in caplog.records if record.levelno >= logging.WARNING]
    assert warnings == [
        f"Leaving out {library / 'other'} from the list of datasets: {refusal(library / 'other', spec_version)}"
    ]
    assert files_of(library) == before
