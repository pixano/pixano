# =================================
# Copyright: CEA-LIST/DIASI/SIALV
# Author : pixano@cea.fr
# License: CECILL-C
# =================================

"""Tests for the /v1 API: camelCase contract, NDArray binary, NER, jobs, error envelope."""

from __future__ import annotations

import json

import numpy as np
import pytest
from fastapi.testclient import TestClient

from pixano_inference.models.detection import DetectionOutput
from pixano_inference.models.embedding import EmbeddingOutput
from pixano_inference.models.ner import NEREntity, NEROutput
from pixano_inference.models.segmentation import SegmentationOutput
from pixano_inference.models.tracking import TrackedFrame, TrackedObject, TrackingOutput
from pixano_inference.models.vlm import UsageInfo, VLMOutput
from pixano_inference.ray.app import create_ray_serve_app
from pixano_inference.ray.config import RayServeConfig
from pixano_inference.schemas.nd_array import NDArrayFloat
from pixano_inference.schemas.rle import CompressedRLE
from pixano_inference.utils.media_security import MediaPolicy
from tests.fakes import FakeHandle, ReadingHandle
from tests.value_image_files import DEPTH_IMAGES, data_uri, jpeg_bytes, npy_bytes


@pytest.fixture
def client():
    app, _ = create_ray_serve_app(RayServeConfig(num_gpus=0))
    return TestClient(app, raise_server_exceptions=False)


def _install(client: TestClient, monkeypatch, *, handle, capability, metadata=None):
    manager = client.app.state.deployment_manager
    monkeypatch.setattr(manager, "get_handle", lambda name: handle)
    monkeypatch.setattr(manager, "get_model_capability", lambda name: capability if handle is not None else None)
    monkeypatch.setattr(manager, "get_model_metadata", lambda name: metadata or {"capability": capability})


# --- Inference: camelCase + typed responses -----------------------------------------


def test_segmentation_camel_and_binary_ndarray(client, monkeypatch):
    scores = NDArrayFloat.from_numpy(np.array([0.9], dtype=np.float32))
    logits = NDArrayFloat.from_numpy(np.array([[0.1, 0.2], [0.3, 0.4]], dtype=np.float32))
    result = SegmentationOutput(
        masks=[[CompressedRLE.from_mask(np.array([[1, 0], [0, 1]], dtype=np.uint8))]],
        scores=scores,
        mask_logits=logits,
    )
    handle = FakeHandle(result)
    _install(client, monkeypatch, handle=handle, capability="segmentation")

    resp = client.post(
        "/v1/inference/segmentation",
        json={"model": "sam2", "image": "https://example.com/x.jpg", "returnLogits": True},
    )
    assert resp.status_code == 200
    body = resp.json()
    # Envelope is camelCase.
    assert "processingTime" in body
    # NDArray serialized as {shape, dtype, data} (not a float list).
    ml = body["data"]["maskLogits"]
    assert set(ml.keys()) == {"shape", "dtype", "data"}
    assert ml["shape"] == [2, 2]
    # camelCase request field accepted.
    assert handle.predict.last_input.return_logits is True
    # And the binary payload round-trips back to the same array.
    restored = NDArrayFloat.model_validate(ml).to_numpy()
    np.testing.assert_allclose(restored, np.array([[0.1, 0.2], [0.3, 0.4]], dtype=np.float32))


def test_detection_route(client, monkeypatch):
    result = DetectionOutput(boxes=[[1, 2, 3, 4]], scores=[0.9], classes=["truck"], masks=None)
    _install(client, monkeypatch, handle=FakeHandle(result), capability="detection")
    resp = client.post("/v1/inference/detection", json={"model": "gd", "image": "https://example.com/x.jpg"})
    assert resp.status_code == 200
    assert resp.json()["data"]["classes"] == ["truck"]


def test_vlm_route(client, monkeypatch):
    result = VLMOutput(
        generated_text="hello",
        usage=UsageInfo(prompt_tokens=1, completion_tokens=2, total_tokens=3),
    )
    _install(client, monkeypatch, handle=FakeHandle(result), capability="vlm")
    resp = client.post(
        "/v1/inference/vlm",
        json={"model": "qwen", "prompt": "hi", "images": ["https://example.com/x.jpg"], "maxNewTokens": 8},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["data"]["generatedText"] == "hello"
    assert body["data"]["usage"]["promptTokens"] == 1


def test_ner_route_is_servable(client, monkeypatch):
    result = NEROutput(entities=[NEREntity(text="Pixano", label="ORG", start=0, end=6, score=0.98)])
    _install(client, monkeypatch, handle=FakeHandle(result), capability="ner")
    resp = client.post("/v1/inference/ner", json={"model": "ner-model", "text": "Pixano rocks"})
    assert resp.status_code == 200
    assert resp.json()["data"]["entities"][0]["label"] == "ORG"


def test_embedding_text_and_image_share_binary_wire(client, monkeypatch):
    vectors = np.arange(8, dtype=np.float32).reshape(2, 4)
    result = EmbeddingOutput(embeddings=NDArrayFloat.from_numpy(vectors), dim=4)
    handle = FakeHandle(result)
    _install(client, monkeypatch, handle=handle, capability="embedding")

    # Text request (batch of 2).
    text_resp = client.post("/v1/inference/embedding", json={"model": "clip", "text": ["a cat", "a dog"]})
    assert text_resp.status_code == 200
    body = text_resp.json()["data"]
    assert body["dim"] == 4
    assert set(body["embeddings"].keys()) == {"shape", "dtype", "data"}
    restored = NDArrayFloat.model_validate(body["embeddings"]).to_numpy()
    np.testing.assert_allclose(restored, vectors)
    assert handle.predict.last_input.text == ["a cat", "a dog"]

    # Image request (URL).
    img_resp = client.post("/v1/inference/embedding", json={"model": "clip", "image": "https://example.com/x.jpg"})
    assert img_resp.status_code == 200


def test_embedding_requires_exactly_one_modality(client, monkeypatch):
    _install(client, monkeypatch, handle=FakeHandle(None), capability="embedding")
    # Neither image nor text -> 422 validation error (never reaches the model).
    resp = client.post("/v1/inference/embedding", json={"model": "clip"})
    assert resp.status_code == 422
    # Both -> 422.
    resp = client.post("/v1/inference/embedding", json={"model": "clip", "text": "a", "image": "https://x/y.jpg"})
    assert resp.status_code == 422


def test_tracking_nested_keyframes_map_to_flat_input(client, monkeypatch):
    result = TrackingOutput(frames=[])
    handle = FakeHandle(result)
    _install(client, monkeypatch, handle=handle, capability="tracking")
    mask = CompressedRLE.from_mask(np.array([[1, 1], [0, 0]], dtype=np.uint8))

    resp = client.post(
        "/v1/inference/tracking",
        json={
            "model": "sam2-video",
            "video": ["f0.png", "f1.png"],
            "objectsIds": [1],
            "frameIndexes": [0],
            "interval": {"startFrame": 0, "endFrame": 1, "direction": "forward"},
            "keyframes": [{"frameIndex": 0, "prompts": {"mask": mask.model_dump(mode="json")}}],
        },
    )
    assert resp.status_code == 200
    sent = handle.predict.last_input
    # Nested prompts flattened onto the internal TrackingKeyframe.
    assert sent.keyframes[0].frame_index == 0
    assert sent.keyframes[0].mask is not None
    assert sent.interval.start_frame == 0 and sent.interval.end_frame == 1


def test_tracking_by_detection_needs_no_prompt_and_returns_boxes(client, monkeypatch):
    """A prompt-free request reaches the model, and its tracks come back by frame with boxes."""

    def person(track_id: int, box: list[float], score: float) -> TrackedObject:
        return TrackedObject(track_id=track_id, box=box, score=score, class_name="person")

    result = TrackingOutput(
        frames=[
            TrackedFrame(
                frame_index=0, objects=[person(1, [12, 30, 80, 190], 0.91), person(2, [200, 41, 260, 180], 0.84)]
            ),
            TrackedFrame(frame_index=1, objects=[person(1, [14, 31, 82, 191], 0.9)]),
        ]
    )
    handle = FakeHandle(result)
    _install(client, monkeypatch, handle=handle, capability="tracking")

    resp = client.post(
        "/v1/inference/tracking",
        json={"model": "bytetrack", "video": ["f0.png", "f1.png"], "classes": ["person"], "boxThreshold": 0.4},
    )

    assert resp.status_code == 200, resp.text
    sent = handle.predict.last_input
    assert sent.objects_ids == [] and sent.frame_indexes == [] and sent.keyframes is None
    assert sent.classes == ["person"] and sent.box_threshold == 0.4
    frames = resp.json()["data"]["frames"]
    assert [frame["frameIndex"] for frame in frames] == [0, 1]
    assert [tracked["trackId"] for tracked in frames[0]["objects"]] == [1, 2]
    assert frames[0]["objects"][1] == {
        "trackId": 2,
        "box": [200.0, 41.0, 260.0, 180.0],
        "score": 0.84,
        "class": "person",
        "mask": None,
    }


def test_tracking_prompts_without_object_ids_are_a_validation_error(client, monkeypatch):
    _install(client, monkeypatch, handle=FakeHandle(None), capability="tracking")

    resp = client.post(
        "/v1/inference/tracking",
        json={
            "model": "sam2-video",
            "video": ["f0.png"],
            "keyframes": [{"frameIndex": 0, "prompts": {"points": [{"x": 1, "y": 1, "label": 1}]}}],
        },
    )

    assert resp.status_code == 422, resp.text
    assert "Prompts require object IDs" in resp.text


def test_segmentation_binary_route(client, monkeypatch):
    result = SegmentationOutput(
        masks=[[CompressedRLE.from_mask(np.array([[1, 0], [0, 1]], dtype=np.uint8))]],
        scores=NDArrayFloat.from_numpy(np.array([0.9], dtype=np.float32)),
    )
    handle = FakeHandle(result)
    _install(client, monkeypatch, handle=handle, capability="segmentation")
    import json

    resp = client.post(
        "/v1/inference/segmentation/binary",
        files=[
            ("metadata", ("metadata.json", json.dumps({"model": "sam2"}), "application/json")),
            ("image", ("image.png", b"binary-image", "image/png")),
        ],
    )
    assert resp.status_code == 200
    assert handle.predict.last_input.image == b"binary-image"


# --- Error envelope -----------------------------------------------------------------


def test_error_envelope_on_missing_model(client, monkeypatch):
    _install(client, monkeypatch, handle=None, capability="segmentation")
    resp = client.post("/v1/inference/segmentation", json={"model": "nope", "image": "https://example.com/x.jpg"})
    assert resp.status_code == 404
    body = resp.json()
    assert set(body["error"].keys()) == {"code", "message", "requestId"}
    assert body["error"]["code"] == "not_found"


def test_capability_mismatch_returns_400(client, monkeypatch):
    result = DetectionOutput(boxes=[], scores=[], classes=[], masks=None)
    _install(client, monkeypatch, handle=FakeHandle(result), capability="detection")
    resp = client.post("/v1/inference/segmentation", json={"model": "gd", "image": "https://example.com/x.jpg"})
    assert resp.status_code == 400
    assert "does not support 'segmentation'" in resp.json()["error"]["message"]


_N = "@number@"  # in the JSON text of a body, the place of the number
_FLOATS = {"modality": "depth", "dtype": "float32"}
# Bodies with a number that is not finite where a range or the pixel values take a finite one.
_NOT_FINITE = {
    "detection range": ("/v1/inference/detection", {"model": "m", "image": "x.npy", "range": [0, _N]}),
    "segmentation scale": (
        "/v1/inference/segmentation",
        {"model": "m", "image": "x.npy", "pixelValues": {**_FLOATS, "scale": _N}},
    ),
    "embedding invalid value": (
        "/v1/inference/embedding",
        {"model": "m", "image": "x.npy", "pixelValues": {**_FLOATS, "invalidValues": [_N]}},
    ),
    "vlm range": (
        "/v1/inference/vlm",
        {"model": "m", "prompt": "hi", "maxNewTokens": 8, "images": ["x.npy"], "range": [[_N, 1]]},
    ),
    "vlm message range": (
        "/v1/inference/vlm",
        {
            "model": "m",
            "maxNewTokens": 8,
            "prompt": [
                {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "x.npy"}, "range": [0, _N]}]}
            ],
        },
    ),
    "tracking range": ("/v1/inference/tracking", {"model": "m", "video": ["x.npy"], "range": [0, _N]}),
    "tracking job valid range": (
        "/v1/inference/tracking/jobs",
        {"model": "m", "video": ["x.npy"], "pixelValues": {**_FLOATS, "validRange": [0, _N]}},
    ),
}


@pytest.mark.parametrize("number", ["NaN", "Infinity", "-Infinity", "1e400"])
@pytest.mark.parametrize("where", sorted(_NOT_FINITE))
def test_a_number_that_is_not_finite_is_a_validation_error(client, where, number):
    """JSON cannot write such a number back: the error leaves out the input that it refuses, as on /binary."""
    route, body = _NOT_FINITE[where]
    content = json.dumps(body).replace(json.dumps(_N), number)  # what Python's JSON reader takes

    resp = client.post(route, content=content, headers={"Content-Type": "application/json"})

    assert resp.status_code == 422, resp.text
    error = resp.json()["error"]
    assert error["code"] == "validation_error"
    assert error["message"] and all("input" not in entry for entry in error["message"])


# --- Jobs ---------------------------------------------------------------------------


def test_tracking_job_submit_status_cancel(client, monkeypatch):
    result = TrackingOutput(frames=[])
    handle = FakeHandle(result, pending=True)  # stays running until cancelled
    _install(client, monkeypatch, handle=handle, capability="tracking")

    submit = client.post(
        "/v1/inference/tracking/jobs",
        json={"model": "sam2-video", "video": ["f0.png"], "objectsIds": [1], "frameIndexes": [0]},
    )
    assert submit.status_code == 202
    body = submit.json()
    assert body["status"] == "running"
    job_id = body["jobId"]

    assert client.get(f"/v1/jobs/{job_id}").json()["status"] == "running"
    assert client.get("/v1/jobs/unknown").status_code == 404

    cancel = client.delete(f"/v1/jobs/{job_id}")
    assert cancel.status_code == 200
    assert cancel.json()["status"] == "canceled"


def test_completed_tracking_job_returns_the_typed_payload(client, monkeypatch):
    """The job payload is the tracking output of the sync route, timestamped, as the client types it."""
    from pixano_inference.schemas import JobStatus

    mask = CompressedRLE.from_mask(np.array([[1, 1], [0, 0]], dtype=np.uint8))
    result = TrackingOutput(frames=[TrackedFrame(frame_index=0, objects=[TrackedObject(track_id=1, mask=mask)])])
    _install(client, monkeypatch, handle=FakeHandle(result), capability="tracking")

    submit = client.post(
        "/v1/inference/tracking/jobs",
        json={"model": "sam2-video", "video": ["f0.png"], "objectsIds": [1], "frameIndexes": [0]},
    )
    assert submit.status_code == 202, submit.text
    assert submit.json()["data"] is None and submit.json()["timestamp"] is not None

    body = None
    for _ in range(50):  # the job task completes on the app's event loop between requests
        body = client.get(f"/v1/jobs/{submit.json()['jobId']}").json()
        if body["status"] != "running":
            break
    assert body is not None and body["status"] == "completed", body

    assert body["data"] == {
        "frames": [
            {
                "frameIndex": 0,
                "objects": [
                    {"trackId": 1, "box": None, "score": None, "class": None, "mask": mask.model_dump(mode="json")}
                ],
            }
        ],
        "range": None,
        "media": None,
    }
    assert body["processingTime"] >= 0.0
    assert JobStatus.model_validate(body).data == result


# --- Value images: what the model gets, and the exact numbers of the answer (DATA-66) -------


BIG = 2**64 - 1
COUNT = {"modality": "count", "dtype": "uint64"}


@pytest.fixture
def default_media_policy(monkeypatch):
    monkeypatch.setattr("pixano_inference.utils.media.get_media_policy", lambda: MediaPolicy())


def _npy_uri(*rows, dtype=np.uint64) -> str:
    return data_uri(npy_bytes(np.array(rows, dtype=dtype)), "application/x-npy")


def test_a_value_image_reaches_the_model_exactly_and_its_answer_keeps_whole_numbers_exact(
    client, monkeypatch, default_media_policy
):
    handle = ReadingHandle(DetectionOutput(boxes=[], scores=[], classes=[]))
    _install(client, monkeypatch, handle=handle, capability="detection")

    resp = client.post(
        "/v1/inference/detection",
        json={
            "model": "m",
            "image": _npy_uri([BIG - 1, BIG]),
            "pixelValues": {**COUNT, "invalidValues": [str(BIG)]},
            "range": [str(BIG - 1), str(BIG)],
        },
    )

    assert resp.status_code == 200, resp.text
    sent = handle.last_input
    assert sent.range == (BIG - 1, BIG) and sent.pixel_values.invalid_values == [BIG]
    assert resp.json()["data"]["media"] == [{"range": [str(BIG - 1), str(BIG)], "width": 2, "height": 1}]


def test_the_answer_gives_the_automatic_range_of_a_depth_map_as_json_numbers(
    client, monkeypatch, default_media_policy
):
    result = SegmentationOutput(masks=[], scores=NDArrayFloat.from_numpy(np.array([0.9], dtype=np.float32)))
    _install(client, monkeypatch, handle=ReadingHandle(result), capability="segmentation")
    depth = data_uri((DEPTH_IMAGES / "000934.png").read_bytes(), "image/png")

    resp = client.post(
        "/v1/inference/segmentation",
        json={"model": "m", "image": depth, "pixelValues": {"modality": "depth", "dtype": "uint16"}},
    )

    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["media"] == [{"range": [1, 6], "width": 3, "height": 2}]


def test_the_answer_says_nothing_of_an_ordinary_image(client, monkeypatch, default_media_policy):
    result = EmbeddingOutput(embeddings=NDArrayFloat.from_numpy(np.zeros((1, 2), dtype=np.float32)), dim=2)
    _install(client, monkeypatch, handle=ReadingHandle(result), capability="embedding")

    resp = client.post("/v1/inference/embedding", json={"model": "m", "image": data_uri(jpeg_bytes(), "image/jpeg")})

    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["media"] == [{"range": None, "width": None, "height": None}]


def test_a_vlm_answer_gives_the_range_of_each_image(client, monkeypatch, default_media_policy):
    result = VLMOutput(generated_text="ok", usage=UsageInfo(prompt_tokens=1, completion_tokens=1, total_tokens=2))
    _install(client, monkeypatch, handle=ReadingHandle(result), capability="vlm")

    resp = client.post(
        "/v1/inference/vlm",
        json={
            "model": "m",
            "prompt": "describe",
            "maxNewTokens": 8,
            "images": [_npy_uri([1, 2], dtype=np.uint16), data_uri(jpeg_bytes(), "image/jpeg")],
            "pixelValues": [{"modality": "depth", "dtype": "uint16"}, None],
            "range": [[200, 10000], None],
        },
    )

    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["media"] == [
        {"range": [200, 10000], "width": 2, "height": 1},
        {"range": None, "width": None, "height": None},
    ]


def test_a_tracking_answer_gives_the_range_of_the_video_and_of_each_frame(client, monkeypatch, default_media_policy):
    _install(client, monkeypatch, handle=ReadingHandle(TrackingOutput(frames=[])), capability="tracking")
    frames = [_npy_uri([3.0, 3.0], dtype=np.float32), _npy_uri([1.0, 2.5], dtype=np.float32)]
    frames.append(_npy_uri([0.0, 9.0], dtype=np.float32))

    resp = client.post("/v1/inference/tracking", json={"model": "m", "video": frames})

    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["range"] == [1.0, 2.5]
    assert [entry["range"] for entry in data["media"]] == [[3.0, 4.0], [1.0, 2.5], [1.0, 2.5]]


@pytest.mark.parametrize("route", ["json", "binary"])
def test_a_tracking_job_answer_keeps_whole_numbers_exact(client, monkeypatch, default_media_policy, route):
    """The video's range, of whole numbers beyond 2⁵³ - 1, comes back from the job as the strings of its digits."""
    _install(client, monkeypatch, handle=ReadingHandle(TrackingOutput(frames=[])), capability="tracking")
    frames = [np.array([[BIG, BIG]], dtype=np.uint64), np.array([[BIG - 1, BIG]], dtype=np.uint64)]
    request = {"model": "m", "pixelValues": COUNT}

    if route == "json":
        submit = client.post(
            "/v1/inference/tracking/jobs", json={**request, "video": [_npy_uri(*frame) for frame in frames]}
        )
    else:
        files = [("metadata", ("metadata.json", json.dumps(request), "application/json"))]
        files += [("frames", (f"{i}.npy", npy_bytes(frame), "application/x-npy")) for i, frame in enumerate(frames)]
        submit = client.post("/v1/inference/tracking/jobs/binary", files=files)
    assert submit.status_code == 202, submit.text

    body = None
    for _ in range(50):
        body = client.get(f"/v1/jobs/{submit.json()['jobId']}").json()
        if body["status"] != "running":
            break
    assert body is not None and body["status"] == "completed", body
    assert body["data"]["range"] == [str(BIG - 1), str(BIG)]
    assert body["data"]["media"] == [
        {"range": [str(BIG), str(BIG + 1)], "width": 2, "height": 1},
        {"range": [str(BIG - 1), str(BIG)], "width": 2, "height": 1},
    ]
