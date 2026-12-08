# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Tests for the inference API router."""

import io
import json
import tempfile
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image as PILImage
from pixano_inference.client import PixanoInferenceClient

from pixano.api.main import create_app
from pixano.api.routers.inference import (
    MAX_TRACKING_FRAMES,
    TRACKING_JOB_REGISTRY,
    ConnectInferenceServerRequest,
    TrackingJobRecord,
)
from pixano.api.settings import Settings, get_settings
from pixano.datasets.dataset import Dataset
from pixano.datasets.dataset_info import DatasetInfo
from pixano.inference.exceptions import InferenceRequestError
from pixano.inference.provider import InferenceProvider
from pixano.inference.providers.gemini import GeminiProvider
from pixano.inference.providers.openai import OpenAIProvider
from pixano.inference.providers.pixano_inference import PixanoInferenceProvider
from pixano.inference.types import (
    CompressedRLEData,
    DetectionOutput,
    DetectionResult,
    ImageMaskGenerationOutput,
    ImageMaskGenerationResult,
    ModelInfo,
    NDArrayData,
    ServerInfo,
    TrackedFrameData,
    TrackedObjectData,
    UsageInfo,
    VideoMaskGenerationJobStatus,
    VideoMaskGenerationOutput,
    VideoMaskGenerationResult,
    VLMOutput,
    VLMResult,
)
from pixano.schemas import Image, Record, SequenceFrame


# A made-up key: the tests check where it travels, and that it is never sent back.
SECRET_KEY = "pix289-secret-key"


def _make_mock_provider(name: str, url: str) -> MagicMock:
    provider = MagicMock(spec=InferenceProvider)
    provider.name = name
    provider.url = url
    provider.get_server_info = AsyncMock(
        return_value=ServerInfo(
            version="1.2.3",
            models=["sam2", "sam2-video", "qwen-vl"],
            models_to_task={
                "sam2": "image_mask_generation",
                "sam2-video": "video_mask_generation",
                "qwen-vl": "vlm",
            },
        )
    )
    provider.list_models = AsyncMock(return_value=[])
    provider.vlm = AsyncMock()
    provider.image_mask_generation = AsyncMock()
    provider.video_mask_generation = AsyncMock()
    provider.submit_video_mask_generation_job = AsyncMock()
    provider.get_video_mask_generation_job = AsyncMock()
    provider.cancel_video_mask_generation_job = AsyncMock()
    provider.detection = AsyncMock()
    return provider


def _make_client(inference_providers=None, default_inference_provider=None) -> tuple[TestClient, Settings]:
    tmp = Path(tempfile.mkdtemp())
    models_dir = tmp / "models"
    models_dir.mkdir()
    library_dir = tmp / "library"
    library_dir.mkdir()

    kwargs: dict = {
        "library_dir": str(library_dir),
        "models_dir": str(models_dir),
    }
    if inference_providers is not None:
        kwargs["inference_providers"] = inference_providers
    if default_inference_provider is not None:
        kwargs["default_inference_provider"] = default_inference_provider

    settings = Settings(**kwargs)

    @lru_cache
    def get_settings_override():
        return settings

    app = create_app(settings)
    app.dependency_overrides[get_settings] = get_settings_override
    return TestClient(app), settings


def _png_bytes(color: tuple[int, int, int]) -> bytes:
    buffer = io.BytesIO()
    PILImage.new("RGB", (8, 8), color=color).save(buffer, format="PNG")
    return buffer.getvalue()


def _create_dataset_with_embedded_views(library_dir: Path) -> tuple[str, str, str, bytes]:
    dataset = Dataset.create(
        library_dir / "inference-fixture",
        DatasetInfo(
            name="inference-fixture",
            description="Dataset for inference router tests.",
            record=Record,
            views={"image": Image, "sequence_frame": SequenceFrame},
        ),
    )
    record = Record(id="record-1")
    image = Image.from_bytes(
        record_id=record.id,
        logical_name="camera",
        raw_bytes=_png_bytes((255, 0, 0)),
        id="image-view-1",
    )
    frames = [
        SequenceFrame.from_bytes(
            record_id=record.id,
            logical_name="camera",
            raw_bytes=_png_bytes((0, 255, 0)),
            timestamp=0.0,
            frame_index=0,
            id="frame-view-0",
        ),
        SequenceFrame.from_bytes(
            record_id=record.id,
            logical_name="camera",
            raw_bytes=_png_bytes((0, 0, 255)),
            timestamp=1.0,
            frame_index=1,
            id="frame-view-1",
        ),
        SequenceFrame.from_bytes(
            record_id=record.id,
            logical_name="camera",
            raw_bytes=_png_bytes((255, 255, 0)),
            timestamp=2.0,
            frame_index=2,
            id="frame-view-2",
        ),
        SequenceFrame.from_bytes(
            record_id=record.id,
            logical_name="camera",
            raw_bytes=_png_bytes((255, 0, 255)),
            timestamp=3.0,
            frame_index=3,
            id="frame-view-3",
        ),
    ]
    dataset.add_records({"records": record, "images": image, "sequence_frames": frames})
    return dataset.info.id, record.id, image.id, image.raw_bytes


class TestInferenceRegistry:
    def test_connected_returns_empty_registry(self):
        client, _ = _make_client()

        response = client.get("/inference/connected")

        assert response.status_code == 200
        assert response.json() == {
            "connected": False,
            "providers": {},
            "default_provider": None,
        }

    def test_connected_returns_seeded_provider(self):
        provider = _make_mock_provider("pixano-inference", "http://127.0.0.1:7463")
        client, _ = _make_client(
            inference_providers={provider.name: provider},
            default_inference_provider=provider.name,
        )

        response = client.get("/inference/connected")

        assert response.status_code == 200
        assert response.json() == {
            "connected": True,
            "providers": {"pixano-inference": {"url": "http://127.0.0.1:7463"}},
            "default_provider": "pixano-inference",
        }

    def test_connect_registers_pixano_inference_singleton(self):
        client, settings = _make_client()
        provider = _make_mock_provider("pixano-inference", "http://127.0.0.1:7463")

        with patch(
            "pixano.api.routers.inference.PixanoInferenceProvider.connect",
            AsyncMock(return_value=provider),
        ) as connect_mock:
            response = client.post("/inference/connect", json={"url": "http://127.0.0.1:7463 "})

        assert response.status_code == 200
        assert response.json() == {
            "status": "connected",
            "provider": "pixano-inference",
            "url": "http://127.0.0.1:7463",
        }
        connect_mock.assert_awaited_once_with("http://127.0.0.1:7463", api_key=None)
        assert "pixano-inference" in settings.inference_providers
        assert settings.default_inference_provider == "pixano-inference"

    def test_connect_bad_url_is_400(self):
        client, _ = _make_client()
        response = client.post("/inference/connect", json={"url": "not-a-url"})
        assert response.status_code == 400

    def test_connect_passes_the_key_of_the_body_to_the_provider(self):
        client, _ = _make_client()
        provider = _make_mock_provider("pixano-inference", "http://127.0.0.1:7463")

        with patch(
            "pixano.api.routers.inference.PixanoInferenceProvider.connect",
            AsyncMock(return_value=provider),
        ) as connect_mock:
            response = client.post(
                "/inference/connect",
                json={"url": "http://127.0.0.1:7463", "provider_type": "pixano-inference", "api_key": SECRET_KEY},
            )

        assert response.status_code == 200
        connect_mock.assert_awaited_once_with("http://127.0.0.1:7463", api_key=SECRET_KEY)
        assert SECRET_KEY not in response.text

    def test_connect_passes_the_key_of_the_body_to_another_provider_type(self):
        client, settings = _make_client()
        provider = _make_mock_provider("openai", "https://api.openai.com")

        with patch("pixano.api.routers.inference.get_provider", MagicMock(return_value=provider)) as get_provider_mock:
            response = client.post("/inference/connect", json={"provider_type": "openai", "api_key": SECRET_KEY})

        assert response.status_code == 200
        assert response.json() == {
            "status": "connected",
            "provider": "openai@api.openai.com:443",
            "url": "https://api.openai.com",
        }
        get_provider_mock.assert_called_once_with("openai", url="https://api.openai.com", api_key=SECRET_KEY)
        assert settings.default_inference_provider == "openai@api.openai.com:443"

    def test_connect_refuses_a_key_in_the_query_string(self):
        client, settings = _make_client()
        provider = _make_mock_provider("pixano-inference", "http://127.0.0.1:7463")

        with patch(
            "pixano.api.routers.inference.PixanoInferenceProvider.connect",
            AsyncMock(return_value=provider),
        ) as connect_mock:
            # The shape the route took before: everything in the query string, and no body.
            old_shape = client.post(
                "/inference/connect", params={"url": "http://127.0.0.1:7463", "api_key": SECRET_KEY}
            )
            # A key in the query string is refused even next to a valid body.
            beside_a_body = client.post(
                "/inference/connect", params={"api_key": SECRET_KEY}, json={"url": "http://127.0.0.1:7463"}
            )

        for response in (old_shape, beside_a_body):
            assert response.status_code == 422, response.text
            detail = response.json()["detail"]
            assert "query string" in detail
            assert "JSON body" in detail
            assert SECRET_KEY not in response.text
        connect_mock.assert_not_awaited()
        assert settings.inference_providers == {}

    def test_connect_without_a_body_is_422(self):
        client, settings = _make_client()

        with patch("pixano.api.routers.inference.PixanoInferenceProvider.connect", AsyncMock()) as connect_mock:
            # The address in the query string, as before, is not read any more.
            response = client.post("/inference/connect", params={"url": "http://127.0.0.1:7463"})

        assert response.status_code == 422
        connect_mock.assert_not_awaited()
        assert settings.inference_providers == {}

    def test_connect_request_hides_the_key_when_printed(self):
        request = ConnectInferenceServerRequest(url="http://127.0.0.1:7463", api_key=SECRET_KEY)

        assert SECRET_KEY not in repr(request)
        assert SECRET_KEY not in str(request.model_dump())


class TestInferenceModels:
    def test_list_models_aggregates_providers(self):
        provider_a = _make_mock_provider("pixano-inference@127.0.0.1:7463", "http://127.0.0.1:7463")
        provider_b = _make_mock_provider("pixano-inference@127.0.0.1:7464", "http://127.0.0.1:7464")
        provider_a.list_models = AsyncMock(
            return_value=[
                ModelInfo(
                    name="sam2",
                    task="image_mask_generation",
                    model_path="facebook/sam2-hiera-tiny",
                    model_class="SAM2",
                )
            ]
        )
        provider_b.list_models = AsyncMock(
            return_value=[
                ModelInfo(
                    name="qwen-vl",
                    task="vlm",
                    model_path="Qwen/Qwen2.5-VL-3B-Instruct",
                    model_class="QwenVL",
                )
            ]
        )
        client, _ = _make_client(
            inference_providers={provider_a.name: provider_a, provider_b.name: provider_b},
            default_inference_provider=provider_a.name,
        )

        response = client.get("/inference/models/list")

        assert response.status_code == 200
        assert response.json() == [
            {
                "name": "sam2",
                "task": "image_mask_generation",
                "provider_name": provider_a.name,
                "model_path": "facebook/sam2-hiera-tiny",
                "model_class": "SAM2",
                "interface": None,
            },
            {
                "name": "qwen-vl",
                "task": "vlm",
                "provider_name": provider_b.name,
                "model_path": "Qwen/Qwen2.5-VL-3B-Instruct",
                "model_class": "QwenVL",
                "interface": None,
            },
        ]

    def test_list_models_serializes_the_interface(self):
        provider = _make_mock_provider("pixano-inference@127.0.0.1:7463", "http://127.0.0.1:7463")
        interface = {
            "capability": "tracking",
            "prompts": [],
            "prompt_free": True,
            "classes": "closed",
            "class_names": ["person", "car"],
            "thresholds": ["box"],
            "interval": False,
            "outputs": ["box", "score", "class"],
        }
        provider.list_models = AsyncMock(
            return_value=[ModelInfo(name="yolo-bytetrack", task="video_mask_generation", interface=interface)]
        )
        client, _ = _make_client(
            inference_providers={provider.name: provider},
            default_inference_provider=provider.name,
        )

        response = client.get("/inference/models/list")

        assert response.status_code == 200
        assert response.json()[0]["interface"] == interface


class TestLegacyRoutesRemoved:
    def test_old_management_routes_are_not_exposed(self):
        client, _ = _make_client()

        for method, path in (
            ("get", "/app/inference/servers/"),
            ("get", "/app/inference/models/"),
            ("get", "/app/settings/"),
            ("get", "/inference/status"),
            ("get", "/inference/models/list-all"),
            ("post", "/inference/models/instantiate"),
            ("delete", "/inference/models/delete/sam2"),
            ("post", "/inference/segmentation"),
            ("post", "/inference/tracking"),
        ):
            response = getattr(client, method)(path)
            assert response.status_code == 404, f"{method} {path} should be gone"

    def test_new_discovery_routes_are_exposed(self):
        client, _ = _make_client()
        # The realigned routes exist (200 with no providers, not a 404 route-not-found).
        assert client.get("/inference/connected").status_code == 200
        assert client.get("/inference/models/list").status_code == 200


class TestImageSegmentation:
    def test_segment_image_uses_requested_provider(self):
        default_provider = _make_mock_provider(
            "pixano-inference@127.0.0.1:7463",
            "http://127.0.0.1:7463",
        )
        target_provider = _make_mock_provider(
            "pixano-inference@127.0.0.1:7464",
            "http://127.0.0.1:7464",
        )
        target_provider.image_mask_generation = AsyncMock(
            return_value=ImageMaskGenerationResult(
                data=ImageMaskGenerationOutput(
                    masks=[[CompressedRLEData(size=[8, 8], counts=b"abc")]],
                    scores=NDArrayData(values=[0.98], shape=[1, 1]),
                    image_embedding=NDArrayData(values=[1.0, 2.0], shape=[1, 2]),
                    high_resolution_features=[NDArrayData(values=[0.5], shape=[1, 1])],
                    mask_logits=NDArrayData(values=[0.1, 0.2, 0.3, 0.4], shape=[1, 2, 2]),
                ),
                timestamp=datetime.fromisoformat("2026-03-20T10:00:00"),
                processing_time=0.12,
                metadata={"backend": "mock"},
                id="seg-1",
                status="SUCCESS",
            )
        )
        client, settings = _make_client(
            inference_providers={
                default_provider.name: default_provider,
                target_provider.name: target_provider,
            },
            default_inference_provider=default_provider.name,
        )
        dataset_id, _, view_id, expected_image_bytes = _create_dataset_with_embedded_views(settings.library_dir)

        response = client.post(
            "/inference/image_mask_generation",
            json={
                "model": "sam2",
                "provider_name": target_provider.name,
                "dataset_id": dataset_id,
                "view_id": view_id,
                "image_embedding": {"values": [1.0, 2.0], "shape": [1, 2]},
                "high_resolution_features": [{"values": [0.5], "shape": [1, 1]}],
                "mask_input": {"values": [0.1, 0.2, 0.3, 0.4], "shape": [1, 2, 2]},
                "points": [[[16, 24], [32, 48]]],
                "labels": [[1, 0]],
                "boxes": [[10, 12, 64, 72]],
                "return_image_embedding": True,
                "return_logits": True,
            },
        )

        assert response.status_code == 200
        assert response.json()["data"]["masks"][0][0] == {"size": [8, 8], "counts": "abc"}
        assert response.json()["data"]["mask_logits"] == {
            "values": [0.1, 0.2, 0.3, 0.4],
            "shape": [1, 2, 2],
        }
        default_provider.image_mask_generation.assert_not_called()
        target_provider.image_mask_generation.assert_called_once()
        input_data = target_provider.image_mask_generation.await_args.kwargs["input_data"]
        assert input_data.image == expected_image_bytes
        assert input_data.boxes == [[10, 12, 64, 72]]
        assert input_data.mask_input == NDArrayData(values=[0.1, 0.2, 0.3, 0.4], shape=[1, 2, 2])
        assert input_data.return_logits is True

    def test_segment_image_returns_404_for_unknown_view(self):
        provider = _make_mock_provider("pixano-inference@127.0.0.1:7463", "http://127.0.0.1:7463")
        client, settings = _make_client(
            inference_providers={provider.name: provider},
            default_inference_provider=provider.name,
        )
        dataset_id, _, _, _ = _create_dataset_with_embedded_views(settings.library_dir)

        response = client.post(
            "/inference/image_mask_generation",
            json={
                "model": "sam2",
                "dataset_id": dataset_id,
                "view_id": "missing-view",
            },
        )

        assert response.status_code == 404
        provider.image_mask_generation.assert_not_called()

    def test_segment_image_preserves_upstream_client_error(self):
        provider = _make_mock_provider("pixano-inference@127.0.0.1:7463", "http://127.0.0.1:7463")
        provider.image_mask_generation = AsyncMock(
            side_effect=InferenceRequestError(
                status_code=400, code="bad_request", message="Part exceeded maximum size of 1024KB."
            )
        )
        client, settings = _make_client(
            inference_providers={provider.name: provider},
            default_inference_provider=provider.name,
        )
        dataset_id, _, view_id, _ = _create_dataset_with_embedded_views(settings.library_dir)

        response = client.post(
            "/inference/image_mask_generation",
            json={
                "model": "sam2",
                "dataset_id": dataset_id,
                "view_id": view_id,
            },
        )

        assert response.status_code == 400
        assert response.json() == {"detail": "Part exceeded maximum size of 1024KB."}

    def test_segment_image_rejects_tracking_only_model(self):
        provider = _make_mock_provider("pixano-inference@127.0.0.1:7463", "http://127.0.0.1:7463")
        provider.list_models = AsyncMock(
            return_value=[
                ModelInfo(
                    name="sam2-video",
                    task="video_mask_generation",
                    model_path="facebook/sam2-hiera-tiny",
                    model_class="SAM2Video",
                )
            ]
        )
        client, settings = _make_client(
            inference_providers={provider.name: provider},
            default_inference_provider=provider.name,
        )
        dataset_id, _, view_id, _ = _create_dataset_with_embedded_views(settings.library_dir)

        response = client.post(
            "/inference/image_mask_generation",
            json={
                "model": "sam2-video",
                "dataset_id": dataset_id,
                "view_id": view_id,
            },
        )

        assert response.status_code == 400
        assert response.json() == {
            "detail": "Model 'sam2-video' is a video_mask_generation model; use /inference/video_mask_generation"
        }
        provider.image_mask_generation.assert_not_called()


def _tracked_output(frames: list[tuple[int, bytes]], track_id: int = 7) -> VideoMaskGenerationOutput:
    """A mask-tracking output: one object per frame, window-relative frame indexes."""
    return VideoMaskGenerationOutput(
        frames=[
            TrackedFrameData(
                frame_index=frame_index,
                objects=[TrackedObjectData(track_id=track_id, mask=CompressedRLEData(size=[8, 8], counts=counts))],
            )
            for frame_index, counts in frames
        ]
    )


class TestVideoTracking:
    def test_track_video_uses_default_provider(self):
        provider = _make_mock_provider("pixano-inference@127.0.0.1:7463", "http://127.0.0.1:7463")
        provider.video_mask_generation = AsyncMock(
            return_value=VideoMaskGenerationResult(
                data=_tracked_output([(0, b"abc"), (1, b"xyz")]),
                timestamp=datetime.fromisoformat("2026-03-20T10:05:00"),
                processing_time=0.45,
                metadata={"backend": "mock"},
                id="track-1",
                status="SUCCESS",
            )
        )
        client, settings = _make_client(
            inference_providers={provider.name: provider},
            default_inference_provider=provider.name,
        )
        dataset_id, record_id, _, _ = _create_dataset_with_embedded_views(settings.library_dir)

        response = client.post(
            "/inference/video_mask_generation",
            json={
                "model": "sam2-video",
                "dataset_id": dataset_id,
                "record_id": record_id,
                "view_name": "camera",
                "start_frame_index": 0,
                "frame_count": 2,
                "objects_ids": [7],
                "prompt_frame_indexes": [1],
                "points": [[[4, 4]]],
                "labels": [[1]],
            },
        )

        assert response.status_code == 200
        data = response.json()["data"]
        assert [frame["frame_index"] for frame in data["frames"]] == [0, 1]
        assert data["frames"][0]["objects"] == [
            {"track_id": 7, "box": None, "score": None, "class_name": None, "mask": {"size": [8, 8], "counts": "abc"}}
        ]
        provider.video_mask_generation.assert_called_once()
        input_data = provider.video_mask_generation.await_args.kwargs["input_data"]
        assert len(input_data.video) == 2
        assert input_data.frame_indexes == [1]

    def test_track_video_rejects_prompt_index_outside_window(self):
        provider = _make_mock_provider("pixano-inference@127.0.0.1:7463", "http://127.0.0.1:7463")
        client, settings = _make_client(
            inference_providers={provider.name: provider},
            default_inference_provider=provider.name,
        )
        dataset_id, record_id, _, _ = _create_dataset_with_embedded_views(settings.library_dir)

        response = client.post(
            "/inference/video_mask_generation",
            json={
                "model": "sam2-video",
                "dataset_id": dataset_id,
                "record_id": record_id,
                "view_name": "camera",
                "start_frame_index": 0,
                "frame_count": 1,
                "objects_ids": [7],
                "prompt_frame_indexes": [99],
            },
        )

        assert response.status_code == 400
        provider.video_mask_generation.assert_not_called()

    def test_track_video_serializes_interval_keyframes(self):
        provider = _make_mock_provider("pixano-inference@127.0.0.1:7463", "http://127.0.0.1:7463")
        provider.video_mask_generation = AsyncMock(
            return_value=VideoMaskGenerationResult(
                data=_tracked_output([(0, b"abc"), (1, b"xyz")]),
                timestamp=datetime.fromisoformat("2026-03-20T10:05:00"),
                processing_time=0.45,
                metadata={"backend": "mock"},
                id="track-interval-1",
                status="SUCCESS",
            )
        )
        client, settings = _make_client(
            inference_providers={provider.name: provider},
            default_inference_provider=provider.name,
        )
        dataset_id, record_id, _, _ = _create_dataset_with_embedded_views(settings.library_dir)

        response = client.post(
            "/inference/video_mask_generation",
            json={
                "model": "sam2-video",
                "dataset_id": dataset_id,
                "record_id": record_id,
                "view_name": "camera",
                "start_frame_index": 1,
                "frame_count": 3,
                "objects_ids": [7],
                "interval": {
                    "start_frame": 2,
                    "end_frame": 3,
                    "direction": "forward",
                },
                "keyframes": [
                    {
                        "frame_index": 2,
                        "mask": {
                            "size": [8, 8],
                            "counts": [4, 8, 52],
                        },
                    }
                ],
            },
        )

        assert response.status_code == 200
        provider.video_mask_generation.assert_called_once()
        input_data = provider.video_mask_generation.await_args.kwargs["input_data"]
        assert input_data.frame_indexes == [1]
        assert input_data.interval == {"start_frame": 1, "end_frame": 2, "direction": "forward"}
        assert input_data.propagate is True
        assert input_data.keyframes == [
            {
                "frame_index": 1,
                "mask": {
                    "size": [8, 8],
                    "counts": [4, 8, 52],
                },
            }
        ]

    def test_track_video_serializes_non_propagating_single_frame_prompt(self):
        provider = _make_mock_provider("pixano-inference@127.0.0.1:7463", "http://127.0.0.1:7463")
        provider.video_mask_generation = AsyncMock(
            return_value=VideoMaskGenerationResult(
                data=_tracked_output([(0, b"abc")]),
                timestamp=datetime.fromisoformat("2026-03-20T10:05:00"),
                processing_time=0.45,
                metadata={"backend": "mock"},
                id="track-single-1",
                status="SUCCESS",
            )
        )
        client, settings = _make_client(
            inference_providers={provider.name: provider},
            default_inference_provider=provider.name,
        )
        dataset_id, record_id, _, _ = _create_dataset_with_embedded_views(settings.library_dir)

        response = client.post(
            "/inference/video_mask_generation",
            json={
                "model": "sam2-video",
                "dataset_id": dataset_id,
                "record_id": record_id,
                "view_name": "camera",
                "start_frame_index": 2,
                "frame_count": 1,
                "objects_ids": [7],
                "prompt_frame_indexes": [2],
                "points": [[[4, 4]]],
                "labels": [[1]],
                "propagate": False,
            },
        )

        assert response.status_code == 200
        provider.video_mask_generation.assert_called_once()
        input_data = provider.video_mask_generation.await_args.kwargs["input_data"]
        assert input_data.frame_indexes == [0]
        assert input_data.propagate is False
        assert len(input_data.video) == 1

    def test_submit_tracking_job_stores_local_job_and_remaps_completed_frames(self):
        provider = _make_mock_provider("pixano-inference@127.0.0.1:7463", "http://127.0.0.1:7463")
        provider.submit_video_mask_generation_job = AsyncMock(
            return_value=VideoMaskGenerationJobStatus(
                job_id="provider-job-1",
                status="running",
            )
        )
        provider.get_video_mask_generation_job = AsyncMock(
            return_value=VideoMaskGenerationJobStatus(
                job_id="provider-job-1",
                status="completed",
                data=_tracked_output([(0, b"abc"), (1, b"xyz")]),
                metadata={"backend": "mock"},
                timestamp=datetime.fromisoformat("2026-03-20T10:05:00"),
                processing_time=0.45,
            )
        )
        client, settings = _make_client(
            inference_providers={provider.name: provider},
            default_inference_provider=provider.name,
        )
        dataset_id, record_id, _, _ = _create_dataset_with_embedded_views(settings.library_dir)

        submit_response = client.post(
            "/inference/video_mask_generation/jobs",
            json={
                "model": "sam2-video",
                "dataset_id": dataset_id,
                "record_id": record_id,
                "view_name": "camera",
                "start_frame_index": 2,
                "frame_count": 2,
                "objects_ids": [7],
                "prompt_frame_indexes": [2],
                "points": [[[4, 4]]],
                "labels": [[1]],
                "propagate": False,
            },
        )

        assert submit_response.status_code == 200
        assert submit_response.json()["status"] == "running"
        provider.submit_video_mask_generation_job.assert_called_once()
        input_data = provider.submit_video_mask_generation_job.await_args.kwargs["input_data"]
        assert input_data.frame_indexes == [0]
        assert input_data.propagate is False

        local_job_id = submit_response.json()["job_id"]
        poll_response = client.get(f"/inference/video_mask_generation/jobs/{local_job_id}")
        assert poll_response.status_code == 200
        assert poll_response.json()["status"] == "completed"
        # Window-relative frame indexes come back as dataset frame indexes.
        assert [frame["frame_index"] for frame in poll_response.json()["data"]["frames"]] == [2, 3]
        provider.get_video_mask_generation_job.assert_awaited_once_with("provider-job-1")

    def test_cancel_tracking_job_marks_job_canceled(self):
        provider = _make_mock_provider("pixano-inference@127.0.0.1:7463", "http://127.0.0.1:7463")
        provider.submit_video_mask_generation_job = AsyncMock(
            return_value=VideoMaskGenerationJobStatus(
                job_id="provider-job-2",
                status="running",
            )
        )
        provider.cancel_video_mask_generation_job = AsyncMock(
            return_value=VideoMaskGenerationJobStatus(
                job_id="provider-job-2",
                status="canceled",
                detail="Tracking job canceled.",
            )
        )
        client, settings = _make_client(
            inference_providers={provider.name: provider},
            default_inference_provider=provider.name,
        )
        dataset_id, record_id, _, _ = _create_dataset_with_embedded_views(settings.library_dir)

        submit_response = client.post(
            "/inference/video_mask_generation/jobs",
            json={
                "model": "sam2-video",
                "dataset_id": dataset_id,
                "record_id": record_id,
                "view_name": "camera",
                "start_frame_index": 0,
                "frame_count": 1,
                "objects_ids": [7],
                "prompt_frame_indexes": [0],
                "points": [[[4, 4]]],
                "labels": [[1]],
                "propagate": False,
            },
        )

        local_job_id = submit_response.json()["job_id"]
        cancel_response = client.delete(f"/inference/video_mask_generation/jobs/{local_job_id}")
        assert cancel_response.status_code == 200
        assert cancel_response.json()["status"] == "canceled"
        provider.cancel_video_mask_generation_job.assert_awaited_once_with("provider-job-2")

        poll_response = client.get(f"/inference/video_mask_generation/jobs/{local_job_id}")
        assert poll_response.status_code == 200
        assert poll_response.json()["status"] == "canceled"
        provider.get_video_mask_generation_job.assert_not_called()

    def test_track_video_preserves_upstream_client_error(self):
        provider = _make_mock_provider("pixano-inference@127.0.0.1:7463", "http://127.0.0.1:7463")
        provider.video_mask_generation = AsyncMock(
            side_effect=InferenceRequestError(status_code=400, code="bad_request", message="Invalid binary metadata")
        )
        client, settings = _make_client(
            inference_providers={provider.name: provider},
            default_inference_provider=provider.name,
        )
        dataset_id, record_id, _, _ = _create_dataset_with_embedded_views(settings.library_dir)

        response = client.post(
            "/inference/video_mask_generation",
            json={
                "model": "sam2-video",
                "dataset_id": dataset_id,
                "record_id": record_id,
                "view_name": "camera",
                "start_frame_index": 0,
                "frame_count": 2,
                "objects_ids": [7],
                "prompt_frame_indexes": [1],
            },
        )

        assert response.status_code == 400
        assert response.json() == {"detail": "Invalid binary metadata"}

    def test_track_video_rejects_runs_over_the_frame_cap(self):
        provider = _make_mock_provider("pixano-inference@127.0.0.1:7463", "http://127.0.0.1:7463")
        client, settings = _make_client(
            inference_providers={provider.name: provider},
            default_inference_provider=provider.name,
        )
        dataset_id, record_id, _, _ = _create_dataset_with_embedded_views(settings.library_dir)
        request = {
            "model": "yolo-bytetrack",
            "dataset_id": dataset_id,
            "record_id": record_id,
            "view_name": "camera",
            "start_frame_index": 0,
            "frame_count": MAX_TRACKING_FRAMES + 1,
            "classes": ["person"],
        }

        for route in ("/inference/video_mask_generation", "/inference/video_mask_generation/jobs"):
            response = client.post(route, json=request)
            assert response.status_code == 400, response.text
            assert f"at most {MAX_TRACKING_FRAMES} frames" in response.json()["detail"]
        provider.video_mask_generation.assert_not_called()
        provider.submit_video_mask_generation_job.assert_not_called()

        # The cap itself is allowed: the window simply holds the frames the record has.
        provider.video_mask_generation = AsyncMock(
            return_value=VideoMaskGenerationResult(
                data=VideoMaskGenerationOutput(frames=[]),
                timestamp=datetime.fromisoformat("2026-03-20T10:05:00"),
                processing_time=0.1,
                metadata={},
                id="track-cap",
                status="SUCCESS",
            )
        )
        response = client.post(
            "/inference/video_mask_generation", json={**request, "frame_count": MAX_TRACKING_FRAMES}
        )
        assert response.status_code == 200, response.text

    def test_track_video_prompt_free_request_passes_classes_and_threshold(self):
        provider = _make_mock_provider("pixano-inference@127.0.0.1:7463", "http://127.0.0.1:7463")
        provider.video_mask_generation = AsyncMock(
            return_value=VideoMaskGenerationResult(
                data=VideoMaskGenerationOutput(
                    frames=[
                        TrackedFrameData(
                            frame_index=0,
                            objects=[
                                TrackedObjectData(track_id=3, box=[1.0, 2.0, 3.0, 4.0], score=0.9, class_name="person")
                            ],
                        ),
                        TrackedFrameData(frame_index=1),
                    ]
                ),
                timestamp=datetime.fromisoformat("2026-03-20T10:05:00"),
                processing_time=0.45,
                metadata={"backend": "mock"},
                id="track-by-detection-1",
                status="SUCCESS",
            )
        )
        client, settings = _make_client(
            inference_providers={provider.name: provider},
            default_inference_provider=provider.name,
        )
        dataset_id, record_id, _, _ = _create_dataset_with_embedded_views(settings.library_dir)

        response = client.post(
            "/inference/video_mask_generation",
            json={
                "model": "yolo-bytetrack",
                "dataset_id": dataset_id,
                "record_id": record_id,
                "view_name": "camera",
                "start_frame_index": 0,
                "frame_count": 2,
                "classes": ["person"],
                "box_threshold": 0.4,
            },
        )

        assert response.status_code == 200
        input_data = provider.video_mask_generation.await_args.kwargs["input_data"]
        assert input_data.objects_ids == []
        assert input_data.frame_indexes == []
        assert input_data.keyframes is None
        assert input_data.points is None
        assert input_data.classes == ["person"]
        assert input_data.box_threshold == 0.4
        assert response.json()["data"]["frames"] == [
            {
                "frame_index": 0,
                "objects": [
                    {"track_id": 3, "box": [1.0, 2.0, 3.0, 4.0], "score": 0.9, "class_name": "person", "mask": None}
                ],
            },
            {"frame_index": 1, "objects": []},
        ]

    def test_poll_tracking_job_surfaces_invalid_provider_response(self):
        provider = _make_mock_provider("pixano-inference@127.0.0.1:7463", "http://127.0.0.1:7463")
        provider.submit_video_mask_generation_job = AsyncMock(
            return_value=VideoMaskGenerationJobStatus(job_id="provider-job-3", status="running")
        )
        provider.get_video_mask_generation_job = AsyncMock(
            side_effect=InferenceRequestError(
                status_code=502,
                code="invalid_response",
                message="Tracking job 'provider-job-3' returned a result Pixano cannot read",
            )
        )
        client, settings = _make_client(
            inference_providers={provider.name: provider},
            default_inference_provider=provider.name,
        )
        dataset_id, record_id, _, _ = _create_dataset_with_embedded_views(settings.library_dir)

        submit_response = client.post(
            "/inference/video_mask_generation/jobs",
            json={
                "model": "sam2-video",
                "dataset_id": dataset_id,
                "record_id": record_id,
                "view_name": "camera",
                "start_frame_index": 0,
                "frame_count": 1,
                "objects_ids": [7],
                "prompt_frame_indexes": [0],
                "points": [[[4, 4]]],
                "labels": [[1]],
                "propagate": False,
            },
        )
        local_job_id = submit_response.json()["job_id"]

        # The error is not an empty result, and the job is not remembered as finished.
        for _ in range(2):
            poll_response = client.get(f"/inference/video_mask_generation/jobs/{local_job_id}")
            assert poll_response.status_code == 502
            assert "cannot read" in poll_response.json()["detail"]
        assert provider.get_video_mask_generation_job.await_count == 2


class TestVLM:
    def test_vlm_uses_requested_provider(self):
        default_provider = _make_mock_provider(
            "pixano-inference@127.0.0.1:7463",
            "http://127.0.0.1:7463",
        )
        target_provider = _make_mock_provider(
            "pixano-inference@127.0.0.1:7464",
            "http://127.0.0.1:7464",
        )
        target_provider.vlm = AsyncMock(
            return_value=VLMResult(
                data=VLMOutput(
                    generated_text="A cat on a red mat.",
                    usage=UsageInfo(prompt_tokens=12, completion_tokens=7, total_tokens=19),
                    generation_config={"temperature": 0.2},
                ),
                timestamp=datetime.fromisoformat("2026-03-20T10:10:00"),
                processing_time=0.25,
                metadata={"backend": "mock"},
                id="vlm-1",
                status="SUCCESS",
            )
        )
        client, _ = _make_client(
            inference_providers={
                default_provider.name: default_provider,
                target_provider.name: target_provider,
            },
            default_inference_provider=default_provider.name,
        )

        response = client.post(
            "/inference/vlm",
            json={
                "model": "qwen-vl",
                "provider_name": target_provider.name,
                "prompt": "Describe the image.",
                "images": ["http://example.com/image.jpg"],
            },
        )

        assert response.status_code == 200
        assert response.json()["data"]["generated_text"] == "A cat on a red mat."
        default_provider.vlm.assert_not_called()
        target_provider.vlm.assert_called_once()


class TestDetection:
    def test_detection_uses_default_provider_when_provider_omitted(self):
        provider = _make_mock_provider("pixano-inference@127.0.0.1:7463", "http://127.0.0.1:7463")
        provider.detection = AsyncMock(
            return_value=DetectionResult(
                data=DetectionOutput(
                    boxes=[[0, 0, 10, 10]],
                    scores=[0.91],
                    classes=["cat"],
                ),
                timestamp=datetime.fromisoformat("2026-03-20T10:15:00"),
                processing_time=0.11,
                metadata={"backend": "mock"},
                id="det-1",
                status="SUCCESS",
            )
        )
        client, _ = _make_client(
            inference_providers={provider.name: provider},
            default_inference_provider=provider.name,
        )

        response = client.post(
            "/inference/detection",
            json={
                "model": "grounding-dino",
                "image": "http://example.com/image.jpg",
                "classes": ["cat"],
            },
        )

        assert response.status_code == 200
        assert response.json()["data"] == {
            "boxes": [[0, 0, 10, 10]],
            "scores": [0.91],
            "classes": ["cat"],
        }
        provider.detection.assert_called_once()


# --- Providers that fail: a real adapter on a stubbed transport ------------------------------


def _external_provider(provider_class, handler):
    """An external provider whose HTTP calls go to ``handler`` instead of the network."""
    provider = provider_class(api_key=SECRET_KEY, url="http://external.test")
    provider._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return provider


def _pixano_inference_provider(handler) -> PixanoInferenceProvider:
    """A pixano-inference provider whose client calls go to ``handler`` instead of the network."""
    provider = PixanoInferenceProvider("http://inference.test")
    provider._client = PixanoInferenceClient("http://inference.test", transport=httpx.MockTransport(handler))
    return provider


def _client_for(provider, registered_as: str | None = None) -> TestClient:
    """A client whose one provider, the default, is registered as ``registered_as``, by default its type."""
    name = registered_as or provider.name
    client, _ = _make_client(inference_providers={name: provider}, default_inference_provider=name)
    return client


def _refuse_connection(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("Connection refused", request=request)


def _drop_connection(request: httpx.Request) -> httpx.Response:
    raise httpx.RemoteProtocolError("Server disconnected without sending a response.", request=request)


def _discovery_then_drop(request: httpx.Request) -> httpx.Response:
    """A pixano-inference server that lists no model, then drops the connection on the inference call."""
    if request.method == "GET" and request.url.path == "/v1/models":
        return httpx.Response(200, json=[])
    if request.method == "GET" and request.url.path == "/v1/info":
        return httpx.Response(200, json={"version": "0.7.1"})
    raise httpx.RemoteProtocolError("Server disconnected without sending a response.", request=request)


_VLM_BODY = {"model": "a-vlm", "prompt": "Describe the image."}
_DETECTION_BODY = {"model": "a-detector", "image": "http://example.com/image.jpg", "classes": ["cat"]}


class TestProviderGaveNoAnswer:
    """INF-27: a provider that gave no answer is a bad gateway, answered as JSON."""

    @pytest.mark.parametrize("provider_class", [OpenAIProvider, GeminiProvider])
    @pytest.mark.parametrize("handler", [_refuse_connection, _drop_connection])
    def test_an_external_provider_without_an_answer_is_a_bad_gateway(self, provider_class, handler):
        provider = _external_provider(provider_class, handler)
        registered_as = f"{provider.name}@external.test:80"

        response = _client_for(provider, registered_as).post("/inference/vlm", json=_VLM_BODY)

        assert response.status_code == 502
        assert response.json() == {"detail": f"The inference provider '{registered_as}' gave no answer."}

    def test_server_info_of_an_external_provider_without_an_answer_is_a_bad_gateway(self):
        provider = _external_provider(OpenAIProvider, _drop_connection)

        response = _client_for(provider, "openai@external.test:80").get("/inference/models/server-info")

        assert response.status_code == 502
        assert response.json() == {"detail": "The inference provider 'openai@external.test:80' gave no answer."}

    def test_the_detail_names_the_provider_the_request_reached(self):
        """Of two providers of one type, the detail names the one that gave no answer, as a request names it."""
        client, _ = _make_client(
            inference_providers={
                "openai@a.test:80": _external_provider(OpenAIProvider, _drop_connection),
                "openai@b.test:80": _external_provider(OpenAIProvider, _drop_connection),
            },
            default_inference_provider="openai@a.test:80",
        )

        response = client.post("/inference/vlm", json={**_VLM_BODY, "provider_name": "openai@b.test:80"})

        assert response.status_code == 502
        assert response.json() == {"detail": "The inference provider 'openai@b.test:80' gave no answer."}

    @pytest.mark.parametrize(
        ("method", "path", "body"),
        [
            ("POST", "/inference/detection", _DETECTION_BODY),
            ("POST", "/inference/vlm", _VLM_BODY),
            ("GET", "/inference/models/server-info", None),
        ],
    )
    def test_a_transport_error_the_pixano_inference_client_lets_through_is_a_bad_gateway(self, method, path, body):
        provider = _pixano_inference_provider(_drop_connection)

        response = _client_for(provider).request(method, path, json=body)

        assert response.status_code == 502
        assert response.json() == {"detail": "The inference provider 'pixano-inference' gave no answer."}

    def test_a_tracking_job_status_without_an_answer_is_a_bad_gateway(self):
        provider = _pixano_inference_provider(_drop_connection)
        TRACKING_JOB_REGISTRY["local-job-no-answer"] = TrackingJobRecord(
            provider_name=provider.name, provider_job_id="provider-job", resolved_frame_indexes=[0]
        )
        try:
            response = _client_for(provider).get("/inference/video_mask_generation/jobs/local-job-no-answer")
        finally:
            del TRACKING_JOB_REGISTRY["local-job-no-answer"]

        assert response.status_code == 502
        assert response.json() == {"detail": "The inference provider 'pixano-inference' gave no answer."}

    @pytest.mark.parametrize("path", ["/inference/video_mask_generation", "/inference/video_mask_generation/jobs"])
    def test_a_tracking_run_or_submission_without_an_answer_is_a_bad_gateway(self, path):
        """INF-27: the tracking run and the submission of a tracking job are guarded as the other routes are."""
        provider = _pixano_inference_provider(_discovery_then_drop)
        client, settings = _make_client(
            inference_providers={provider.name: provider}, default_inference_provider=provider.name
        )
        dataset_id, record_id, _, _ = _create_dataset_with_embedded_views(settings.library_dir)

        response = client.post(
            path,
            json={
                "model": "sam2-video",
                "dataset_id": dataset_id,
                "record_id": record_id,
                "view_name": "camera",
                "start_frame_index": 0,
                "frame_count": 1,
                "objects_ids": [7],
                "prompt_frame_indexes": [0],
                "boxes": [[1, 2, 3, 4]],
            },
        )

        assert response.status_code == 502
        assert response.json() == {"detail": "The inference provider 'pixano-inference' gave no answer."}


def _answer_with(body: bytes):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=body, headers={"content-type": "application/json"})

    return handler


class TestProviderAnswerPixanoCannotRead:
    """INF-35: an answer that no schema of the client checks, and that Pixano cannot read, is a bad gateway."""

    @pytest.mark.parametrize(
        ("provider_class", "body"),
        [(OpenAIProvider, b'{"choices": []}'), (GeminiProvider, b"<html>maintenance</html>")],
    )
    def test_an_external_vlm_answer_that_lacks_what_the_adapter_reads_is_a_bad_gateway(self, provider_class, body):
        provider = _external_provider(provider_class, _answer_with(body))

        response = _client_for(provider).post("/inference/vlm", json=_VLM_BODY)

        assert response.status_code == 502
        assert "cannot read" in response.json()["detail"]

    def test_server_info_whose_info_answer_is_not_a_json_object_is_a_bad_gateway(self):
        provider = _pixano_inference_provider(_answer_with(b"<html>maintenance</html>"))

        response = _client_for(provider).get("/inference/models/server-info")

        assert response.status_code == 502
        assert response.json() == {
            "detail": "The pixano-inference server's answer to GET /v1/info is not a JSON object."
        }


class TestTaskTheProviderDoesNotServe:
    """INF-29: a request for a task that its provider does not serve is answered 400."""

    @pytest.mark.parametrize(
        ("path", "body", "task"),
        [
            ("/inference/detection", _DETECTION_BODY, "detection"),
            ("/inference/embedding", {"model": "a-vlm", "text": "a cat"}, "embedding"),
        ],
    )
    def test_an_external_provider_refuses_a_task_other_than_vlm(self, path, body, task):
        provider = _external_provider(OpenAIProvider, _refuse_connection)

        response = _client_for(provider).post(path, json=body)

        assert response.status_code == 400
        assert response.json() == {"detail": f"Provider 'openai' does not support {task}"}

    def test_a_mask_route_refuses_a_model_its_provider_does_not_list(self):
        # The task check lets through a model that no list of the provider names; the provider refuses it.
        provider = _external_provider(OpenAIProvider, _answer_with(b'{"data": []}'))
        client, settings = _make_client(
            inference_providers={provider.name: provider}, default_inference_provider=provider.name
        )
        dataset_id, _, image_id, _ = _create_dataset_with_embedded_views(settings.library_dir)

        response = client.post(
            "/inference/image_mask_generation",
            json={"model": "sam2", "dataset_id": dataset_id, "view_id": image_id, "points": [[[4, 4]]]},
        )

        assert response.status_code == 400
        assert response.json() == {"detail": "Provider 'openai' does not support image mask generation"}


def _discovery_only(request: httpx.Request) -> httpx.Response:
    """A pixano-inference server that lists no model, and must receive no inference call."""
    if request.method == "GET" and request.url.path == "/v1/models":
        return httpx.Response(200, json=[])
    if request.method == "GET" and request.url.path == "/v1/info":
        return httpx.Response(200, json={"version": "0.7.1"})
    raise AssertionError(f"{request.method} {request.url.path} must not be sent")


class TestBodyThatCannotBecomeAWireRequest:
    """INF-30: a body the wire schema refuses, or that Pixano cannot convert to it, is answered 422."""

    @pytest.mark.parametrize(
        "body",
        [
            pytest.param({"model": "clip", "image": "data:image/png;base64,AAAA", "text": "a cat"}, id="both"),
            pytest.param({"model": "clip"}, id="neither"),
        ],
    )
    def test_an_embedding_without_exactly_one_input_is_refused(self, body):
        provider = _pixano_inference_provider(_discovery_only)

        response = _client_for(provider).post("/inference/embedding", json=body)

        assert response.status_code == 422
        assert "exactly one of 'image' or 'text'" in response.json()["detail"]

    @pytest.mark.parametrize(
        ("prompts", "message"),
        [
            pytest.param({"boxes": [[1, 2, 3]]}, "Each box should have 4 coordinates", id="box-of-3"),
            pytest.param({"points": [[[1, 2, 3]]], "labels": [[1]]}, "Each point should have 2", id="point-of-3"),
            pytest.param(
                {"mask_input": {"values": [1.0, 2.0], "shape": [3]}}, "cannot reshape", id="values-not-filling-shape"
            ),
        ],
    )
    def test_a_mask_request_that_cannot_become_a_wire_request_is_refused(self, prompts, message):
        provider = _pixano_inference_provider(_discovery_only)
        client, settings = _make_client(
            inference_providers={provider.name: provider}, default_inference_provider=provider.name
        )
        dataset_id, _, image_id, _ = _create_dataset_with_embedded_views(settings.library_dir)

        response = client.post(
            "/inference/image_mask_generation",
            json={"model": "sam2", "dataset_id": dataset_id, "view_id": image_id, **prompts},
        )

        assert response.status_code == 422
        assert message in response.json()["detail"]

    @pytest.mark.parametrize(
        ("prompts", "message"),
        [
            pytest.param({"boxes": [[1, 2, 3]]}, "boxes[0]: a box has 4 coordinates", id="flat-box-of-3"),
            pytest.param({"points": [[[1]]]}, "points[0][0]: a point has 2 coordinates", id="flat-point-of-1"),
            pytest.param({"points": [[[1, 2], [3, 4]]], "labels": [[1]]}, "labels[0]: point 1", id="label-missing"),
        ],
    )
    @pytest.mark.parametrize("path", ["/inference/video_mask_generation", "/inference/video_mask_generation/jobs"])
    def test_a_flat_tracking_prompt_that_cannot_be_converted_is_refused(self, path, prompts, message):
        provider = _pixano_inference_provider(_discovery_only)
        client, settings = _make_client(
            inference_providers={provider.name: provider}, default_inference_provider=provider.name
        )
        dataset_id, record_id, _, _ = _create_dataset_with_embedded_views(settings.library_dir)

        response = client.post(
            path,
            json={
                "model": "sam2-video",
                "dataset_id": dataset_id,
                "record_id": record_id,
                "view_name": "camera",
                "start_frame_index": 0,
                "frame_count": 1,
                "objects_ids": [7],
                "prompt_frame_indexes": [0],
                **prompts,
            },
        )

        assert response.status_code == 422
        assert message in response.json()["detail"]
