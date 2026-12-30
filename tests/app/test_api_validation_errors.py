# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""A body that a route cannot read is answered 422 with what is wrong in it, never 500 (API-4, API-5).

Python reads NaN, Infinity and 1e400 in a JSON body as numbers that JSON cannot write back. FastAPI's own
answer repeats the input of each error, and failed to write such a number: the request was answered 500.
"""

import tempfile
from functools import lru_cache
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pixano.api.settings import Settings, get_settings
from tests.fixtures.deployment import deploy


def _client() -> TestClient:
    tmp = Path(tempfile.mkdtemp())
    (tmp / "library").mkdir()
    (tmp / "models").mkdir()
    settings = Settings(library_dir=str(tmp / "library"), models_dir=str(tmp / "models"))

    @lru_cache
    def get_settings_override():
        return settings

    app = deploy(settings)
    app.dependency_overrides[get_settings] = get_settings_override
    # A server error comes back as the answer that a client gets, not raised in the test.
    return TestClient(app, raise_server_exceptions=False)


def _post(client: TestClient, path: str, body: str):
    """Post a body written as text: NaN, Infinity and 1e400 are no JSON that the client of the tests writes."""
    return client.post(path, content=body, headers={"content-type": "application/json"})


SEGMENT = '"model": "sam2", "dataset_id": "d", "view_id": "v"'
DETECT = '"model": "grounding-dino", "image": "http://example.com/image.png", "classes": ["car"]'


@pytest.mark.parametrize(
    ("path", "body", "loc"),
    [
        pytest.param(
            "/inference/image_mask_generation", f'{{{SEGMENT}, "range": [0, 1e400]}}', ["body", "range", 1], id="inf"
        ),
        pytest.param(
            "/inference/image_mask_generation", f'{{{SEGMENT}, "range": [NaN, 1]}}', ["body", "range", 0], id="nan"
        ),
        pytest.param(
            "/inference/image_mask_generation",
            f'{{{SEGMENT}, "range": [-Infinity, 1]}}',
            ["body", "range", 0],
            id="minus-infinity",
        ),
        pytest.param(
            "/inference/detection",
            f'{{{DETECT}, "pixel_values": {{"modality": "depth", "dtype": "float32", "invalid_values": [NaN]}}}}',
            ["body", "pixel_values", "invalid_values", 0],
            id="invalid-value",
        ),
        pytest.param(
            "/inference/vlm",
            '{"model": "qwen-vl", "prompt": "Describe.", "max_new_tokens": 1e400}',
            ["body", "max_new_tokens"],
            id="max-new-tokens",
        ),
        pytest.param(
            "/inference/image_mask_generation",
            f'{{{SEGMENT}, "points": [[[NaN, 1]]]}}',
            ["body", "points", 0, 0, 0],
            id="point",
        ),
        pytest.param("/io/analyze", '{"source": NaN}', ["body", "source"], id="another-router"),
    ],
)
def test_non_finite_numbers_are_refused_with_422(path: str, body: str, loc: list):
    response = _post(_client(), path, body)

    assert response.status_code == 422, response.text
    answer = response.json()
    assert answer.keys() == {"detail"}
    (error,) = [error for error in answer["detail"] if error["loc"] == loc]
    assert error["msg"]
    assert error["type"]
    # Its input is no number that JSON writes.
    assert "input" not in error


def test_each_error_keeps_what_json_writes_of_it():
    response = _post(_client(), "/inference/vlm", '{"model": 5, "prompt": "Describe.", "max_new_tokens": 1e400}')

    assert response.status_code == 422, response.text
    by_field = {tuple(error["loc"]): error for error in response.json()["detail"]}
    assert by_field[("body", "model")] == {
        "type": "string_type",
        "loc": ["body", "model"],
        "msg": "Input should be a valid string",
        "input": 5,
    }
    assert by_field[("body", "max_new_tokens")] == {
        "type": "finite_number",
        "loc": ["body", "max_new_tokens"],
        "msg": "Input should be a finite number",
    }


def test_a_validation_error_keeps_its_body():
    """Guard: an error that JSON writes is answered as FastAPI answers it, its input and its context included."""
    client = _client()

    response = client.post("/inference/vlm", json={"prompt": "Describe."})

    assert response.status_code == 422
    assert response.json() == {
        "detail": [
            {"type": "missing", "loc": ["body", "model"], "msg": "Field required", "input": {"prompt": "Describe."}}
        ]
    }

    response = client.post(
        "/inference/video_mask_generation",
        json={
            "model": "sam2-video",
            "dataset_id": "d",
            "record_id": "r",
            "view_name": "camera",
            "start_frame_index": 0,
            "frame_count": 0,
        },
    )

    assert response.status_code == 422
    assert response.json() == {
        "detail": [
            {
                "type": "greater_than_equal",
                "loc": ["body", "frame_count"],
                "msg": "Input should be greater than or equal to 1",
                "input": 0,
                "ctx": {"ge": 1},
            }
        ]
    }
