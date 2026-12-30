# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Tests for the inference API router."""

import base64
import io
import json
import re
import tempfile
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import numpy as np
from fastapi.testclient import TestClient
from PIL import Image as PILImage
from pixano_inference.client import PixanoInferenceClient

from pixano.api.routers.inference import MAX_TRACKING_FRAMES, ConnectInferenceServerRequest
from pixano.api.settings import Settings, get_settings
from pixano.datasets.dataset_info import DatasetInfo
from pixano.datasets.io.testing import create_dataset
from pixano.datasets.pixel_values import PixelValueSpec
from pixano.inference.exceptions import InferenceRequestError
from pixano.inference.provider import InferenceProvider
from pixano.inference.providers.pixano_inference import PixanoInferenceProvider
from pixano.inference.types import (
    CompressedRLEData,
    DetectionOutput,
    DetectionResult,
    EmbeddingOutput,
    EmbeddingResult,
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
from tests.datasets._value_image_files import pixels_of, save_npy, write_tiff
from tests.fixtures.deployment import deploy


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

    app = deploy(settings)
    app.dependency_overrides[get_settings] = get_settings_override
    return TestClient(app), settings


def _png_bytes(color: tuple[int, int, int]) -> bytes:
    buffer = io.BytesIO()
    PILImage.new("RGB", (8, 8), color=color).save(buffer, format="PNG")
    return buffer.getvalue()


def _create_dataset_with_embedded_views(client: TestClient) -> tuple[str, str, str, bytes]:
    catalogue = client.app.state.catalogue
    dataset = create_dataset(
        catalogue.library_dir / "inference-fixture",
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


# A whole number beyond ±(2⁵³ − 1) goes in JSON as the string of its digits (DATA-66): 2⁵³ − 1 is the last that
# stays a JSON number, 2⁵³ the first that does not, and 2⁶⁴ − 1 the largest uint64.
_LAST_EXACT = 2**53 - 1
_FIRST_ROUNDED = 2**53
_UINT64_MAX = 2**64 - 1

_DEPTH_PNG = Path(__file__).resolve().parents[1] / "assets" / "depth_images" / "000934.png"
_DEPTH = PixelValueSpec(modality="depth", dtype="uint16", unit="m", scale=0.001)
_HEAT = PixelValueSpec(modality="thermal", dtype="uint16", default_display_range=(10, 30))
_WIDE = PixelValueSpec(modality="intensity", dtype="uint64", invalid_values=(_UINT64_MAX,))
_MIXED = PixelValueSpec(modality="depth", dtype="uint16")


@dataclass(frozen=True)
class _ValueViews:
    """The dataset of `_create_dataset_with_value_views`.

    Attributes:
        dataset_id: Its ID.
        record_id: The ID of its one record.
        files: The file that each image view of the record stores, by view. The ID of the image of a view
            `<view>` is `<view>-view`; the frames are `depth-frame-0` to `depth-frame-2`.
    """

    dataset_id: str
    record_id: str
    files: dict[str, bytes]


def _create_dataset_with_value_views(client: TestClient) -> _ValueViews:
    """A record whose views hold value images of each kind, an ordinary image, and frames of a value view.

    `depth` holds a 16-bit PNG of 3x2 declared uint16, `camera` an ordinary RGB PNG, `cloud` a float32 `.npy`
    that its view does not declare, `heat` a uint16 TIFF declared with a default display range, `wide` a uint64
    `.npy` declared with the invalid value 2⁶⁴ − 1, and `mixed` a float32 `.npy` in a view declared uint16
    (DATA-64). The frame view `depth_frames` holds three frames of the 16-bit PNG, declared as `depth` is.
    """
    work = Path(tempfile.mkdtemp())
    files = {
        "depth": _DEPTH_PNG.read_bytes(),
        "camera": _png_bytes((255, 0, 0)),
        "cloud": save_npy(work / "cloud.npy", pixels_of("float32")).read_bytes(),
        "heat": write_tiff(work / "heat.tif", pixels_of("uint16")).read_bytes(),
        "wide": save_npy(work / "wide.npy", pixels_of("uint64")).read_bytes(),
        "mixed": save_npy(work / "mixed.npy", pixels_of("float32")).read_bytes(),
    }
    dataset = create_dataset(
        client.app.state.catalogue.library_dir / "value-images-fixture",
        DatasetInfo(
            name="value-images-fixture",
            description="Value images for inference router tests.",
            record=Record,
            views={**dict.fromkeys(files, Image), "depth_frames": SequenceFrame},
            pixel_values={"depth": _DEPTH, "heat": _HEAT, "wide": _WIDE, "mixed": _MIXED, "depth_frames": _DEPTH},
        ),
    )
    record = Record(id="record-1")
    images = [
        Image.from_bytes(record_id=record.id, logical_name=view, raw_bytes=data, id=f"{view}-view")
        for view, data in files.items()
    ]
    frames = [
        SequenceFrame.from_bytes(
            record_id=record.id,
            logical_name="depth_frames",
            raw_bytes=files["depth"],
            timestamp=float(index),
            frame_index=index,
            id=f"depth-frame-{index}",
        )
        for index in range(3)
    ]
    dataset.add_records({"records": record, "images": images, "sequence_frames": frames})
    return _ValueViews(dataset_id=dataset.info.id, record_id=record.id, files=files)


def _data_uri(mime: str, data: bytes) -> str:
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


def _segmentation_result() -> ImageMaskGenerationResult:
    return ImageMaskGenerationResult(
        data=ImageMaskGenerationOutput(
            masks=[[CompressedRLEData(size=[2, 3], counts=b"abc")]], scores=NDArrayData(values=[0.9], shape=[1, 1])
        ),
        timestamp=datetime.fromisoformat("2026-03-20T10:00:00"),
        processing_time=0.1,
        metadata={},
        id="seg-1",
        status="SUCCESS",
    )


def _vlm_result() -> VLMResult:
    return VLMResult(
        data=VLMOutput(
            generated_text="A wall, one meter away.",
            usage=UsageInfo(prompt_tokens=12, completion_tokens=7, total_tokens=19),
        ),
        timestamp=datetime.fromisoformat("2026-03-20T10:10:00"),
        processing_time=0.2,
        metadata={},
        id="vlm-1",
        status="SUCCESS",
    )


def _embedding_result(count: int) -> EmbeddingResult:
    return EmbeddingResult(
        data=EmbeddingOutput(embedding=NDArrayData(values=[0.0] * (2 * count), shape=[count, 2]), dim=2),
        timestamp=datetime.fromisoformat("2026-03-20T10:20:00"),
        processing_time=0.05,
        metadata={},
        id="emb-1",
        status="SUCCESS",
    )


def _pixano_inference_on_a_mock_server() -> tuple[PixanoInferenceProvider, list[str]]:
    """A real `PixanoInferenceProvider` whose server is an `httpx.MockTransport`, and the bodies that it sends.

    The server serves the segmentation model `sam2` and answers each call with one mask.
    """
    bodies: list[str] = []
    scores = np.array([0.9], dtype=np.float32)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == "/v1/models":
            return httpx.Response(200, json=[{"name": "sam2", "capability": "segmentation", "status": "RUNNING"}])
        bodies.append(request.content.decode())
        answer = {
            "masks": [[{"size": [2, 3], "counts": "abc"}]],
            "scores": {"shape": [1], "dtype": "float32", "data": base64.b64encode(scores.tobytes()).decode("ascii")},
        }
        return httpx.Response(
            200,
            json={
                "id": "seg-1",
                "status": "success",
                "timestamp": "2026-03-20T10:00:00",
                "processingTime": 0.1,
                "metadata": {},
                "data": answer,
            },
        )

    provider = PixanoInferenceProvider("http://pixano-inference.test")
    provider._client = PixanoInferenceClient("http://pixano-inference.test", transport=httpx.MockTransport(handler))
    return provider, bodies


def _segmentation_body(views: _ValueViews, view: str, **fields) -> dict:
    return {
        "model": "sam2",
        "dataset_id": views.dataset_id,
        "view_id": f"{view}-view",
        "points": [[[1, 1]]],
        "labels": [[1]],
        **fields,
    }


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
        client, _ = _make_client(
            inference_providers={
                default_provider.name: default_provider,
                target_provider.name: target_provider,
            },
            default_inference_provider=default_provider.name,
        )
        dataset_id, _, view_id, expected_image_bytes = _create_dataset_with_embedded_views(client)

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
        client, _ = _make_client(
            inference_providers={provider.name: provider},
            default_inference_provider=provider.name,
        )
        dataset_id, _, _, _ = _create_dataset_with_embedded_views(client)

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
        client, _ = _make_client(
            inference_providers={provider.name: provider},
            default_inference_provider=provider.name,
        )
        dataset_id, _, view_id, _ = _create_dataset_with_embedded_views(client)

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
        client, _ = _make_client(
            inference_providers={provider.name: provider},
            default_inference_provider=provider.name,
        )
        dataset_id, _, view_id, _ = _create_dataset_with_embedded_views(client)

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
        client, _ = _make_client(
            inference_providers={provider.name: provider},
            default_inference_provider=provider.name,
        )
        dataset_id, record_id, _, _ = _create_dataset_with_embedded_views(client)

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
        client, _ = _make_client(
            inference_providers={provider.name: provider},
            default_inference_provider=provider.name,
        )
        dataset_id, record_id, _, _ = _create_dataset_with_embedded_views(client)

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
        client, _ = _make_client(
            inference_providers={provider.name: provider},
            default_inference_provider=provider.name,
        )
        dataset_id, record_id, _, _ = _create_dataset_with_embedded_views(client)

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
        client, _ = _make_client(
            inference_providers={provider.name: provider},
            default_inference_provider=provider.name,
        )
        dataset_id, record_id, _, _ = _create_dataset_with_embedded_views(client)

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
        client, _ = _make_client(
            inference_providers={provider.name: provider},
            default_inference_provider=provider.name,
        )
        dataset_id, record_id, _, _ = _create_dataset_with_embedded_views(client)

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
        client, _ = _make_client(
            inference_providers={provider.name: provider},
            default_inference_provider=provider.name,
        )
        dataset_id, record_id, _, _ = _create_dataset_with_embedded_views(client)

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
        client, _ = _make_client(
            inference_providers={provider.name: provider},
            default_inference_provider=provider.name,
        )
        dataset_id, record_id, _, _ = _create_dataset_with_embedded_views(client)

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
        client, _ = _make_client(
            inference_providers={provider.name: provider},
            default_inference_provider=provider.name,
        )
        dataset_id, record_id, _, _ = _create_dataset_with_embedded_views(client)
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
        client, _ = _make_client(
            inference_providers={provider.name: provider},
            default_inference_provider=provider.name,
        )
        dataset_id, record_id, _, _ = _create_dataset_with_embedded_views(client)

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
        client, _ = _make_client(
            inference_providers={provider.name: provider},
            default_inference_provider=provider.name,
        )
        dataset_id, record_id, _, _ = _create_dataset_with_embedded_views(client)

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


class TestValueImages:
    """The routes send each value image with the pixel values of its view and its range (INF-36, INF-37, DATA-66)."""

    def test_segment_image_sends_the_views_pixel_values_and_the_callers_range(self):
        provider = _make_mock_provider("pixano-inference", "http://127.0.0.1:7463")
        provider.image_mask_generation = AsyncMock(return_value=_segmentation_result())
        client, _ = _make_client(
            inference_providers={provider.name: provider}, default_inference_provider=provider.name
        )
        views = _create_dataset_with_value_views(client)

        response = client.post(
            "/inference/image_mask_generation", json=_segmentation_body(views, "depth", range=[2, 5])
        )

        assert response.status_code == 200, response.text
        input_data = provider.image_mask_generation.await_args.kwargs["input_data"]
        assert input_data.image == views.files["depth"]
        assert input_data.pixel_values == _DEPTH
        assert input_data.range == (2, 5)

    def test_an_ordinary_view_is_sent_as_before(self):
        """Guard: an ordinary image goes as the same file and data URI as before, with no pixel values nor range."""
        server, bodies = _pixano_inference_on_a_mock_server()
        provider = _make_mock_provider("mock", "http://127.0.0.1:7464")
        provider.image_mask_generation = AsyncMock(return_value=_segmentation_result())
        provider.vlm = AsyncMock(return_value=_vlm_result())
        provider.video_mask_generation = AsyncMock(
            return_value=VideoMaskGenerationResult(
                data=_tracked_output([(0, b"abc")]),
                timestamp=datetime.fromisoformat("2026-03-20T10:05:00"),
                processing_time=0.1,
                metadata={},
                id="track-1",
                status="SUCCESS",
            )
        )
        client, _ = _make_client(
            inference_providers={"pixano-inference": server, provider.name: provider},
            default_inference_provider="pixano-inference",
        )
        views = _create_dataset_with_value_views(client)
        video_dataset_id, record_id, _, _ = _create_dataset_with_embedded_views(client)
        camera = views.files["camera"]

        response = client.post("/inference/image_mask_generation", json=_segmentation_body(views, "camera"))

        assert response.status_code == 200, response.text
        (body,) = [json.loads(text) for text in bodies]
        assert body["image"] == _data_uri("image/png", camera)
        assert body.get("pixelValues") is None
        assert body.get("range") is None

        response = client.post(
            "/inference/image_mask_generation", json=_segmentation_body(views, "camera", provider_name=provider.name)
        )

        assert response.status_code == 200, response.text
        input_data = provider.image_mask_generation.await_args.kwargs["input_data"]
        assert input_data.image == camera
        assert getattr(input_data, "pixel_values", None) is None
        assert getattr(input_data, "range", None) is None

        response = client.post(
            "/inference/vlm",
            json={
                "model": "qwen-vl",
                "provider_name": provider.name,
                "prompt": "Describe the image.",
                "dataset_id": views.dataset_id,
                "image_ids": ["camera-view"],
            },
        )

        assert response.status_code == 200, response.text
        input_data = provider.vlm.await_args.kwargs["input_data"]
        assert input_data.images == [_data_uri("image/png", camera)]
        assert getattr(input_data, "pixel_values", None) is None
        assert getattr(input_data, "range", None) is None

        response = client.post(
            "/inference/video_mask_generation",
            json={
                "model": "sam2-video",
                "provider_name": provider.name,
                "dataset_id": video_dataset_id,
                "record_id": record_id,
                "view_name": "camera",
                "start_frame_index": 0,
                "frame_count": 1,
                "objects_ids": [7],
                "prompt_frame_indexes": [0],
                "points": [[[4, 4]]],
                "labels": [[1]],
            },
        )

        assert response.status_code == 200, response.text
        input_data = provider.video_mask_generation.await_args.kwargs["input_data"]
        assert input_data.video == [_png_bytes((0, 255, 0))]
        assert getattr(input_data, "pixel_values", None) is None
        assert getattr(input_data, "range", None) is None

    def test_value_images_reach_the_server_as_their_files_their_numbers_exact(self):
        server, bodies = _pixano_inference_on_a_mock_server()
        client, _ = _make_client(
            inference_providers={"pixano-inference": server}, default_inference_provider="pixano-inference"
        )
        views = _create_dataset_with_value_views(client)

        for body in (
            _segmentation_body(views, "cloud"),
            _segmentation_body(views, "heat"),
            _segmentation_body(views, "wide", range=[_LAST_EXACT, str(_FIRST_ROUNDED)]),
        ):
            response = client.post("/inference/image_mask_generation", json=body)
            assert response.status_code == 200, response.text

        cloud, heat, wide = bodies
        # The files that the dataset holds, each named by its own type (INF-36).
        assert json.loads(cloud)["image"] == _data_uri("application/x-npy", views.files["cloud"])
        assert json.loads(heat)["image"] == _data_uri("image/tiff", views.files["heat"])
        assert json.loads(wide)["image"] == _data_uri("application/x-npy", views.files["wide"])
        # A view that declares nothing sends neither: the server reads its image on its automatic range (INF-39).
        assert json.loads(cloud).get("pixelValues") is None
        assert json.loads(cloud).get("range") is None
        # Without a range from the caller, the default display range of the view (INF-37, DATA-63).
        assert json.loads(heat)["pixelValues"]["dtype"] == "uint16"
        assert json.loads(heat)["range"] == [10, 30]
        # 2⁵³ − 1 stays a number, 2⁵³ and 2⁶⁴ − 1 go as the strings of their digits (DATA-66).
        assert re.search(r'"range":\s*\[9007199254740991,\s*"9007199254740992"\]', wide)
        assert re.search(r'"invalidValues":\s*\["18446744073709551615"\]', wide)

    def test_a_range_reads_whole_numbers_given_as_digits(self):
        provider = _make_mock_provider("pixano-inference", "http://127.0.0.1:7463")
        provider.image_mask_generation = AsyncMock(return_value=_segmentation_result())
        client, _ = _make_client(
            inference_providers={provider.name: provider}, default_inference_provider=provider.name
        )
        views = _create_dataset_with_value_views(client)

        for given, read in (
            ([_LAST_EXACT, str(_FIRST_ROUNDED)], (_LAST_EXACT, _FIRST_ROUNDED)),
            ([str(-_FIRST_ROUNDED - 1), str(_UINT64_MAX)], (-_FIRST_ROUNDED - 1, _UINT64_MAX)),
            ([0.5, 1.5], (0.5, 1.5)),
        ):
            response = client.post(
                "/inference/image_mask_generation", json=_segmentation_body(views, "wide", range=given)
            )

            assert response.status_code == 200, response.text
            input_data = provider.image_mask_generation.await_args.kwargs["input_data"]
            assert input_data.range == read
            assert [type(end) for end in input_data.range] == [type(end) for end in read]

    def test_a_range_that_is_not_two_ordered_numbers_is_refused_with_422(self):
        provider = _make_mock_provider("pixano-inference", "http://127.0.0.1:7463")
        provider.image_mask_generation = AsyncMock(return_value=_segmentation_result())
        provider.video_mask_generation = AsyncMock()
        provider.detection = AsyncMock()
        client, _ = _make_client(
            inference_providers={provider.name: provider}, default_inference_provider=provider.name
        )
        views = _create_dataset_with_value_views(client)

        for value_range in (["1e3", 5], [5, 5], [6, 5], [1, 2, 3], [1], [True, 5], ["ten", 20], "1,5"):
            response = client.post(
                "/inference/image_mask_generation", json=_segmentation_body(views, "depth", range=value_range)
            )

            assert response.status_code == 422, (value_range, response.text)
            assert any("range" in error["loc"] for error in response.json()["detail"]), response.text
        response = client.post(
            "/inference/video_mask_generation",
            json={
                "model": "sam2-video",
                "dataset_id": views.dataset_id,
                "record_id": views.record_id,
                "view_name": "depth_frames",
                "start_frame_index": 0,
                "frame_count": 2,
                "objects_ids": [7],
                "prompt_frame_indexes": [0],
                "points": [[[1, 1]]],
                "labels": [[1]],
                "range": ["1e3", 5],
            },
        )
        assert response.status_code == 422, response.text
        response = client.post(
            "/inference/detection",
            json={
                "model": "grounding-dino",
                "image": "http://example.com/image.png",
                "classes": ["car"],
                "range": [5, 5],
            },
        )
        assert response.status_code == 422, response.text
        provider.image_mask_generation.assert_not_called()
        provider.video_mask_generation.assert_not_called()
        provider.detection.assert_not_called()

    def test_track_video_and_its_job_send_the_views_pixel_values_and_range(self):
        provider = _make_mock_provider("pixano-inference", "http://127.0.0.1:7463")
        provider.video_mask_generation = AsyncMock(
            return_value=VideoMaskGenerationResult(
                data=_tracked_output([(0, b"abc"), (1, b"xyz")]),
                timestamp=datetime.fromisoformat("2026-03-20T10:05:00"),
                processing_time=0.1,
                metadata={},
                id="track-1",
                status="SUCCESS",
            )
        )
        provider.submit_video_mask_generation_job = AsyncMock(
            return_value=VideoMaskGenerationJobStatus(job_id="provider-job-1", status="running")
        )
        client, _ = _make_client(
            inference_providers={provider.name: provider}, default_inference_provider=provider.name
        )
        views = _create_dataset_with_value_views(client)
        body = {
            "model": "sam2-video",
            "dataset_id": views.dataset_id,
            "record_id": views.record_id,
            "view_name": "depth_frames",
            "start_frame_index": 0,
            "frame_count": 2,
            "objects_ids": [7],
            "prompt_frame_indexes": [0],
            "points": [[[1, 1]]],
            "labels": [[1]],
        }

        response = client.post("/inference/video_mask_generation", json={**body, "range": [2, 5]})

        assert response.status_code == 200, response.text
        input_data = provider.video_mask_generation.await_args.kwargs["input_data"]
        assert input_data.video == [views.files["depth"]] * 2
        assert input_data.pixel_values == _DEPTH
        assert input_data.range == (2, 5)

        response = client.post(
            "/inference/video_mask_generation/jobs", json={**body, "range": ["1", str(_UINT64_MAX)]}
        )

        assert response.status_code == 200, response.text
        input_data = provider.submit_video_mask_generation_job.await_args.kwargs["input_data"]
        assert input_data.pixel_values == _DEPTH
        assert input_data.range == (1, _UINT64_MAX)

        # Without a range, the call carries the view's pixel values alone.
        response = client.post("/inference/video_mask_generation/jobs", json=body)

        assert response.status_code == 200, response.text
        input_data = provider.submit_video_mask_generation_job.await_args.kwargs["input_data"]
        assert input_data.pixel_values == _DEPTH
        assert input_data.range is None

    def test_vlm_gives_each_image_the_pixel_values_and_range_of_its_view(self):
        provider = _make_mock_provider("pixano-inference", "http://127.0.0.1:7463")
        provider.vlm = AsyncMock(return_value=_vlm_result())
        client, _ = _make_client(
            inference_providers={provider.name: provider}, default_inference_provider=provider.name
        )
        views = _create_dataset_with_value_views(client)

        response = client.post(
            "/inference/vlm",
            json={
                "model": "qwen-vl",
                "prompt": "How far is the wall?",
                "dataset_id": views.dataset_id,
                "image_ids": ["depth-view", "camera-view", "cloud-view", "wide-view"],
                "range": [[1, 6], None, None, [_LAST_EXACT, str(_FIRST_ROUNDED)]],
            },
        )

        assert response.status_code == 200, response.text
        input_data = provider.vlm.await_args.kwargs["input_data"]
        assert input_data.images == [
            _data_uri("image/png", views.files["depth"]),
            _data_uri("image/png", views.files["camera"]),
            _data_uri("application/x-npy", views.files["cloud"]),
            _data_uri("application/x-npy", views.files["wide"]),
        ]
        assert input_data.pixel_values == [_DEPTH, None, None, _WIDE]
        assert input_data.range == [(1, 6), None, None, (_LAST_EXACT, _FIRST_ROUNDED)]

    def test_vlm_refuses_a_range_without_the_images_it_goes_with(self):
        provider = _make_mock_provider("pixano-inference", "http://127.0.0.1:7463")
        provider.vlm = AsyncMock(return_value=_vlm_result())
        client, _ = _make_client(
            inference_providers={provider.name: provider}, default_inference_provider=provider.name
        )
        call = {"model": "qwen-vl", "prompt": "How far is the wall?"}

        for body in (
            {**call, "range": [[1, 6]]},
            {**call, "image_ids": ["depth-view"], "range": [[1, 6]]},
            {**call, "dataset_id": "value-images-fixture", "image_ids": [], "range": [[1, 6]]},
            {
                **call,
                "dataset_id": "value-images-fixture",
                "image_ids": ["depth-view", "camera-view"],
                "range": [[1, 6]],
            },
        ):
            response = client.post("/inference/vlm", json=body)

            assert response.status_code == 422, (body, response.text)
            assert "'range'" in response.json()["detail"][0]["msg"], response.text
        provider.vlm.assert_not_called()

    def test_detection_and_embedding_take_pixel_values_and_range_from_the_body(self):
        provider = _make_mock_provider("pixano-inference", "http://127.0.0.1:7463")
        provider.detection = AsyncMock(
            return_value=DetectionResult(
                data=DetectionOutput(boxes=[[0, 0, 2, 2]], scores=[0.9], classes=["car"]),
                timestamp=datetime.fromisoformat("2026-03-20T10:15:00"),
                processing_time=0.1,
                metadata={},
                id="det-1",
                status="SUCCESS",
            )
        )
        provider.embedding = AsyncMock(side_effect=lambda input_data: _embedding_result(len(input_data.image)))
        client, _ = _make_client(
            inference_providers={provider.name: provider}, default_inference_provider=provider.name
        )
        image = "data:application/x-npy;base64,AAAA"
        photo = "http://example.com/photo.jpg"

        response = client.post(
            "/inference/detection",
            json={
                "model": "grounding-dino",
                "image": image,
                "classes": ["car"],
                "pixel_values": _WIDE.to_json(),
                "range": [_LAST_EXACT, str(_FIRST_ROUNDED)],
            },
        )

        assert response.status_code == 200, response.text
        input_data = provider.detection.await_args.kwargs["input_data"]
        assert input_data.pixel_values == _WIDE
        assert input_data.pixel_values.invalid_values == (_UINT64_MAX,)
        assert input_data.range == (_LAST_EXACT, _FIRST_ROUNDED)

        response = client.post(
            "/inference/embedding",
            json={
                "model": "clip",
                "image": [image, photo],
                "pixel_values": [_DEPTH.to_json(), None],
                "range": [[1000, 1200], None],
            },
        )

        assert response.status_code == 200, response.text
        input_data = provider.embedding.await_args.kwargs["input_data"]
        assert input_data.pixel_values == [_DEPTH, None]
        assert input_data.range == [(1000, 1200), None]

        # One image goes with one value of each.
        response = client.post(
            "/inference/embedding",
            json={"model": "clip", "image": image, "pixel_values": _WIDE.to_json(), "range": [1, str(_UINT64_MAX)]},
        )

        assert response.status_code == 200, response.text
        input_data = provider.embedding.await_args.kwargs["input_data"]
        assert input_data.pixel_values == _WIDE
        assert input_data.range == (1, _UINT64_MAX)

    def test_embedding_refuses_pixel_values_and_ranges_not_aligned_with_its_images(self):
        provider = _make_mock_provider("pixano-inference", "http://127.0.0.1:7463")
        provider.embedding = AsyncMock(side_effect=lambda input_data: _embedding_result(2))
        client, _ = _make_client(
            inference_providers={provider.name: provider}, default_inference_provider=provider.name
        )
        images = ["data:image/png;base64,AAAA", "data:image/png;base64,BBBB"]

        for body, message in (
            ({"image": images, "pixel_values": [_DEPTH.to_json()]}, "'pixel_values' has 1 values for 2 images"),
            ({"image": images, "range": [[1, 2], [3, 4], None]}, "'range' has 3 values for 2 images"),
            ({"image": images, "range": [1, 2]}, "'range' must be a list, one per image"),
            ({"image": images[0], "range": [[1, 2]]}, "'range' must be one value, as the call has one image"),
            ({"text": "a wall", "pixel_values": _DEPTH.to_json()}, "'pixel_values' goes with the images of the call"),
        ):
            response = client.post("/inference/embedding", json={"model": "clip", **body})

            assert response.status_code == 422, (body, response.text)
            assert message in response.json()["detail"][0]["msg"], response.text
        provider.embedding.assert_not_called()

    @staticmethod
    def _external_provider() -> tuple:
        """A vLLM server reached as an external provider, OpenAI-compatible, and the requests that it gets."""
        from pixano.inference.providers.openai import VLLMProvider

        requests: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(200, json={"choices": [{"message": {"content": "A wall."}}]})

        provider = VLLMProvider(url="http://external.test", api_key="made-up-key")
        provider._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        return provider, requests

    def test_vlm_with_an_external_provider_sends_its_value_images_in_gray(self):
        """INF-40: each value image goes as an 8-bit gray PNG of its file, on the range of the call, else on the
        default display range of its view, else on its automatic range; the ordinary image as it is stored."""
        from pixano.datasets.value_images import decode
        from pixano.datasets.value_ranges import automatic_range, holds_value, paint_gray

        provider, requests = self._external_provider()
        client, _ = _make_client(inference_providers={"vllm": provider}, default_inference_provider="vllm")
        views = _create_dataset_with_value_views(client)

        response = client.post(
            "/inference/vlm",
            json={
                "model": "a-vlm",
                "prompt": "How far is the wall?",
                "dataset_id": views.dataset_id,
                "image_ids": ["depth-view", "camera-view", "cloud-view", "heat-view", "wide-view"],
                "range": [[2, 5], None, None, None, None],
            },
        )

        assert response.status_code == 200, response.text
        assert response.json()["data"]["generated_text"] == "A wall."
        (request,) = requests
        [message] = json.loads(request.content)["messages"]
        depth, camera, cloud, heat, wide = (part["image_url"]["url"] for part in message["content"][1:])

        def grays(sent: str) -> list[list[int]]:
            assert sent.startswith("data:image/png;base64,"), sent[:60]
            with PILImage.open(io.BytesIO(base64.b64decode(sent.split(",", 1)[1]))) as picture:
                assert picture.mode == "L"
                return np.asarray(picture).tolist()

        def painted(view: str, spec: PixelValueSpec | None, value_range=None) -> list[list[int]]:
            pixels = decode(views.files[view])
            on = value_range if value_range is not None else automatic_range(pixels, spec)
            return paint_gray(pixels, on, holds_value(pixels, spec)).tolist()

        # The numbers 1 to 6 of the depth map, on 2 to 5.
        assert grays(depth) == [[0, 0, 85], [170, 255, 255]]
        assert camera == _data_uri("image/png", views.files["camera"])
        assert grays(cloud) == painted("cloud", None)
        assert grays(heat) == painted("heat", _HEAT, (10, 30))
        assert grays(wide) == painted("wide", _WIDE)

    def test_vlm_with_an_external_provider_refuses_a_value_image_of_another_type_with_422(self):
        """INF-41: the `.npy` of float32 numbers of a view declared uint16 is refused with 422, the message naming both
        types, and the provider gets nothing, not even the other images of the call."""
        provider, requests = self._external_provider()
        client, _ = _make_client(inference_providers={"vllm": provider}, default_inference_provider="vllm")
        views = _create_dataset_with_value_views(client)

        response = client.post(
            "/inference/vlm",
            json={
                "model": "a-vlm",
                "prompt": "How far is the wall?",
                "dataset_id": views.dataset_id,
                "image_ids": ["depth-view", "mixed-view"],
            },
        )

        assert response.status_code == 422, response.text
        assert response.json()["detail"] == (
            "'images[1]' holds float32 numbers, and its pixel values declare uint16: it is not sent with them. "
            "Save it as uint16 numbers, or declare float32."
        )
        assert requests == []
