# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The detection kind: where its boxes land, what it does with each failure, and that it writes every
box beside those an image holds."""

import io
import json
from collections.abc import Iterable
from types import SimpleNamespace
from typing import Any

import pytest
from conftest import History, rows_of
from PIL import Image as PILImage
from pixano_inference.client import PixanoInferenceError
from pixano_worker.kinds import MODEL_TASK_MARKER, DetectionKind, TransientError
from pixano_worker.kinds.inference import witness_image
from pixano_worker.media import ResolvedMedia
from pixano_worker.writer import JobWriter, ModelIdentity

from pixano.datasets.io.testing import create_dataset
from pixano.inference.media import bytes_to_data_uri
from pixano.schemas import Entity


WIDTH, HEIGHT = 200, 100


class _Inference:
    """An inference that answers, for each image, the boxes a test gave it."""

    def __init__(self) -> None:
        self.answers: dict[str, list[tuple[list[int], float, str]]] = {}
        self.bad: set[str] = set()
        self.status_for_everything: int | None = None
        self.code_for_everything = "error"
        self.calls: list[Any] = []
        self.opened = self.closed = 0

    def client(self, *_args: Any, **_kwargs: Any) -> "_Inference":
        self.opened += 1
        return self

    def __enter__(self) -> "_Inference":
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.closed += 1

    def list_models(self) -> list[Any]:
        return [SimpleNamespace(name="yolo", model_path="yolo26s.pt", capability="detection")]

    def detection(self, request: Any, **_kwargs: Any) -> Any:
        self.calls.append(request)
        if self.status_for_everything is not None:
            raise PixanoInferenceError(self.status_for_everything, self.code_for_everything, "refused")
        if request.image in self.bad:
            raise PixanoInferenceError(500, "internal_error", "Inference error.")
        found = self.answers.get(request.image, [])
        return SimpleNamespace(
            data=SimpleNamespace(
                boxes=[box for box, _, _ in found],
                scores=[score for _, score, _ in found],
                classes=[name for _, _, name in found],
            )
        )


def _png(width: int, height: int) -> bytes:
    buffer = io.BytesIO()
    PILImage.new("RGB", (width, height)).save(buffer, format="PNG")
    return buffer.getvalue()


class _Reader:
    """Images of 200 × 100 pixels, designated by path; some missing, some whose size the dataset
    does not record, some of those unreadable, and the requests an earlier job processed: none by default.

    As in a real dataset, a view designated by path carries no bytes of its own: the dataset
    offers none, and only its file can be read, through `open_media`.
    """

    def __init__(
        self,
        missing: set[str] = frozenset(),  # type: ignore[assignment]
        unsized: set[str] = frozenset(),  # type: ignore[assignment]
        unreadable: set[str] = frozenset(),  # type: ignore[assignment]
        earlier: set[str] = frozenset(),  # type: ignore[assignment]
    ) -> None:
        self.missing, self.unsized, self.unreadable, self.earlier = missing, unsized, unreadable, earlier
        tables = {"bboxes": object, "entities": Entity, "images": object}
        self.dataset = SimpleNamespace(info=SimpleNamespace(tables=tables))

    def has_table(self, table_name: str) -> bool:
        return table_name in self.dataset.info.tables

    def processed(self, request_ids: Iterable[str]) -> set[str]:
        return set(request_ids) & self.earlier

    def open_media(self, table_name: str, view: Any) -> Any:
        """The file a view names, as this worker reads it."""
        return io.BytesIO(b"not an image" if view.id in self.unreadable else _png(WIDTH, HEIGHT))

    def rows(self, table_name: str, ids: list[str]) -> list[Any]:
        return [
            SimpleNamespace(
                id=view_id,
                record_id=f"rec-{view_id}",
                uri=f"/medias/{view_id}.jpg",
                width=0 if view_id in self.unsized else WIDTH,
                height=0 if view_id in self.unsized else HEIGHT,
            )
            for view_id in ids
            if view_id not in self.missing
        ]

    def resolve_media(self, table_name: str, view: Any) -> ResolvedMedia | None:
        return ResolvedMedia(view.uri, designation="path", reason="path")


@pytest.fixture
def inference(monkeypatch: pytest.MonkeyPatch) -> _Inference:
    fake = _Inference()
    monkeypatch.setattr("pixano_worker.kinds.inference.SyncPixanoInferenceClient", fake.client)
    return fake


KIND = DetectionKind("http://inference", "")
PARAMS = KIND.validate_params({"model": "yolo"})


def _process(reader: _Reader, view_ids: list[str], params: Any = PARAMS) -> tuple[dict[str, Any], Any]:
    payload = {"table": "images", "view_ids": view_ids}
    result = KIND.process(reader, payload, params)  # type: ignore[arg-type]
    return result, KIND.outcome(result, payload, len(view_ids))


class TestParameters:
    def test_names_no_model_and_asks_the_form_for_a_served_one(self) -> None:
        schema = KIND.params_schema()

        assert "model" in schema["required"]
        assert schema["properties"]["model"][MODEL_TASK_MARKER] == "detection"

    @pytest.mark.parametrize("removed", [{"replace_previous": True}, {"overlap_threshold": 0.5}])
    def test_cannot_be_asked_to_delete_boxes_or_to_leave_some_out(self, removed: dict[str, Any]) -> None:
        with pytest.raises(ValueError, match="Extra inputs are not permitted"):
            KIND.validate_params({"model": "yolo", **removed})

    def test_the_provenance_records_what_was_computed_not_how_the_engine_ran(self) -> None:
        assert set(KIND.provenance_params(PARAMS)) == {"model", "media", "classes", "box_threshold"}


class TestWhatItAsks:
    """What tells whether an earlier job asked the same (JOB-161)."""

    @staticmethod
    def _asked(view_id: str = "a", **params: Any) -> str:
        return KIND.request_id(KIND.validate_params({"model": "yolo", "classes": ["cat", "dog"], **params}), view_id)

    @pytest.mark.parametrize(
        "params",
        [
            {"classes": ["dog", "cat"]},
            {"classes": ["cat", "dog", "cat"]},
            {"media": ["image"], "box_threshold": 0.5},
            {"chunk_size": 1, "max_retries": 0, "request_timeout_s": 1},
        ],
        ids=["classes in another order", "a class twice", "defaults given", "how the engine runs it"],
    )
    def test_the_same_parameters_given_otherwise_ask_the_same(self, params: dict[str, Any]) -> None:
        assert self._asked(**params) == self._asked()

    @pytest.mark.parametrize(
        "other",
        [{"model": "detr"}, {"box_threshold": 0.4}, {"classes": ["cat"]}, {"classes": []}, {"view_id": "b"}],
        ids=["model", "threshold", "classes", "every class", "image"],
    )
    def test_another_parameter_or_image_asks_another_thing(self, other: dict[str, Any]) -> None:
        assert self._asked(**other) != self._asked()


class TestPlacement:
    def test_pixel_corners_become_a_normalised_top_left_and_size(self, inference: _Inference) -> None:
        inference.answers["/medias/a.jpg"] = [([20, 10, 120, 60], 0.9, "car")]

        result, _ = _process(_Reader(), ["a"])

        assert result["media"][0]["boxes"] == [[0.1, 0.1, 0.5, 0.5]]

    def test_a_box_past_the_image_is_cut_at_its_edge(self, inference: _Inference) -> None:
        inference.answers["/medias/a.jpg"] = [([-10, -5, 250, 150], 0.9, "car")]

        result, _ = _process(_Reader(), ["a"])

        assert result["media"][0]["boxes"] == [[0.0, 0.0, 1.0, 1.0]]

    def test_a_box_reduced_to_nothing_is_not_one(self, inference: _Inference) -> None:
        inference.answers["/medias/a.jpg"] = [([300, 10, 400, 60], 0.9, "car"), ([10, 10, 10, 60], 0.8, "dog")]

        result, _ = _process(_Reader(), ["a"])

        assert result["media"][0]["boxes"] == []

    def test_only_the_classes_asked_for_are_kept_even_from_a_closed_vocabulary_model(
        self, inference: _Inference
    ) -> None:
        """YOLO ignores `classes`, and a user asking for cars got
        the 80 COCO classes."""
        inference.answers["/medias/a.jpg"] = [([20, 10, 120, 60], 0.9, "Car"), ([0, 0, 50, 50], 0.8, "dog")]

        result, _ = _process(_Reader(), ["a"], KIND.validate_params({"model": "yolo", "classes": ["car"]}))

        assert result["media"][0]["classes"] == ["Car"]

    def test_the_classes_asked_for_are_sent_and_none_means_the_models_own(self, inference: _Inference) -> None:
        _process(_Reader(), ["a"])
        _process(_Reader(), ["a"], KIND.validate_params({"model": "yolo", "classes": ["zebra"]}))

        assert [request.classes for request in inference.calls] == [None, ["zebra"]]


class TestFailures:
    def test_a_medium_the_server_refuses_costs_only_itself(self, inference: _Inference) -> None:
        inference.bad = {"/medias/b.jpg"}

        _, outcome = _process(_Reader(), ["a", "b", "c"])

        assert outcome.produced == 2
        assert [(item.item_id, item.detail["record_id"]) for item in outcome.quarantined] == [("b", "rec-b")]

    def test_a_server_that_refuses_every_medium_it_was_asked_about_is_asked_whether_it_is_at_fault(
        self, inference: _Inference
    ) -> None:
        """The same job submitted again skips those the first processed: the server is not asked about them, and
        they say nothing of it now. Refusing all it was asked about, even the witness, it hands the chunk back
        rather than send the medium to the quarantine (JOB-45)."""
        inference.status_for_everything = 500
        earlier = {KIND.request_id(PARAMS, view_id) for view_id in ("a", "c")}

        with pytest.raises(TransientError, match="witness"):
            _process(_Reader(earlier=earlier), ["a", "b", "c"])

        assert [call.image for call in inference.calls] == ["/medias/b.jpg", witness_image()]

    def test_a_medium_refused_even_as_bytes_beside_those_an_earlier_job_processed_costs_only_itself(
        self, inference: _Inference
    ) -> None:
        """The witness passes, and so does nothing of the medium, by path or as the bytes of its file: the medium is
        at fault, and goes to the quarantine beside those the first job processed."""
        as_bytes = bytes_to_data_uri(_png(WIDTH, HEIGHT))
        inference.bad = {"/medias/b.jpg", as_bytes}
        earlier = {KIND.request_id(PARAMS, view_id) for view_id in ("a", "c")}

        _, outcome = _process(_Reader(earlier=earlier), ["a", "b", "c"])

        assert (outcome.produced, outcome.skipped, [item.item_id for item in outcome.quarantined]) == (0, 2, ["b"])
        assert [call.image for call in inference.calls] == ["/medias/b.jpg", witness_image(), as_bytes]

    def test_a_medium_where_the_model_sees_nothing_is_produced(self, inference: _Inference) -> None:
        """No box is an answer."""
        _, outcome = _process(_Reader(), ["a"])

        assert outcome.produced == 1

    def test_a_size_the_dataset_does_not_record_is_read_from_the_image(self, inference: _Inference) -> None:
        """A dataset imported by URI records no size; its boxes are placed all the same."""
        inference.answers["/medias/a.jpg"] = [([20, 10, 120, 60], 0.9, "car")]

        result, outcome = _process(_Reader(unsized={"a"}), ["a"])

        assert outcome.quarantined == []
        assert result["media"][0]["boxes"] == [[0.1, 0.1, 0.5, 0.5]]

    def test_the_size_of_an_image_imported_by_uri_is_read_from_its_file(
        self, inference: _Inference, tmp_path: Any, history: History
    ) -> None:
        """Such a view carries no bytes, and the first version
        of this fallback read only bytes — every image of voc_2007_uri went to quarantine."""
        from pixano_worker.media import MediaResolver
        from pixano_worker.reader import JobReader

        from pixano.datasets import Dataset
        from pixano.datasets.dataset_info import DatasetInfo
        from pixano.schemas import BBox, Entity, Image, Record

        media = tmp_path / "media"
        media.mkdir()
        (media / "a.png").write_bytes(_png(WIDTH, HEIGHT))
        dataset = create_dataset(
            tmp_path / "ds",
            DatasetInfo(id="ds", name="ds", record=Record, entity=Entity, bbox=BBox, views={"image": Image}),
        )
        dataset.add_records({"records": [Record(id="r1")]})
        dataset.add_data(
            "images",
            [Image(id="a", record_id="r1", logical_name="image", uri=str(media / "a.png"), width=0, height=0)],
            raise_or_warn="none",
        )
        reader = JobReader(
            lambda: dataset, MediaResolver(str(media), "/inference-media"), history=history.lookup("job-1")
        )
        inference.answers["/inference-media/a.png"] = [([20, 10, 120, 60], 0.9, "car")]

        result, outcome = _process(reader, ["a"])  # type: ignore[arg-type]

        assert outcome.quarantined == []
        assert result["media"][0]["boxes"] == [[0.1, 0.1, 0.5, 0.5]]

    def test_an_image_too_large_to_measure_costs_only_itself(
        self, inference: _Inference, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Pillow refuses to open an image with too many pixels, with an
        error that is not an OSError — uncaught, it failed the whole chunk for one image."""
        monkeypatch.setattr(PILImage, "MAX_IMAGE_PIXELS", WIDTH * HEIGHT // 4)

        _, outcome = _process(_Reader(unsized={"a"}), ["a", "b"])

        assert [(item.item_id, item.reason) for item in outcome.quarantined] == [("a", "image size unknown")]
        assert outcome.produced == 1

    def test_the_client_is_closed_with_the_chunk(self, inference: _Inference) -> None:
        """A client holds a connection pool, and one was left per chunk."""
        _process(_Reader(), ["a", "b"])

        assert inference.opened == inference.closed == 1

    def test_the_client_is_closed_even_when_the_chunk_fails(self, inference: _Inference) -> None:
        inference.status_for_everything = 503

        with pytest.raises(TransientError):
            _process(_Reader(), ["a"])

        assert inference.closed == inference.opened

    def test_a_medium_whose_size_cannot_be_known_is_quarantined_without_a_call(self, inference: _Inference) -> None:
        """Its boxes could not be placed: they are stored relative to its size."""
        _, outcome = _process(_Reader(unsized={"a"}, unreadable={"a"}), ["a", "b"])

        assert [(item.item_id, item.reason) for item in outcome.quarantined] == [("a", "image size unknown")]
        assert len(inference.calls) == 1

    def test_a_missing_medium_is_quarantined(self, inference: _Inference) -> None:
        _, outcome = _process(_Reader(missing={"a"}), ["a", "b"])

        assert [(item.item_id, item.reason) for item in outcome.quarantined] == [("a", "media not found")]

    @pytest.mark.parametrize("status", [0, 503])
    def test_a_server_that_does_not_answer_makes_the_chunk_transient(self, inference: _Inference, status: int) -> None:
        inference.status_for_everything = status

        with pytest.raises(TransientError):
            _process(_Reader(), ["a", "b"])

    def test_a_request_that_can_never_pass_fails_the_chunk(self, inference: _Inference) -> None:
        inference.status_for_everything = 404

        with pytest.raises(PixanoInferenceError):
            _process(_Reader(), ["a"])

    def test_an_answer_the_worker_cannot_read_fails_the_chunk(self, inference: _Inference) -> None:
        """What the client raises for a successful answer that does not match its schema — a client
        and a server of different versions: no medium is at fault, so none goes to quarantine."""
        inference.status_for_everything, inference.code_for_everything = 200, "invalid_response"

        with pytest.raises(PixanoInferenceError, match="invalid_response"):
            _process(_Reader(), ["a", "b"])

        assert len(inference.calls) == 1, "no witness, no second image: the contract fails them all"

    def test_a_server_that_refuses_everything_even_the_witness_is_not_the_medias_fault(
        self, inference: _Inference
    ) -> None:
        """A chunk of one image, all refused: the witness image tells the server's fault apart."""
        inference.status_for_everything = 500

        with pytest.raises(TransientError, match="witness"):
            _process(_Reader(), ["a"])


class TestPlanning:
    def test_a_dataset_without_a_box_table_is_refused(self, inference: _Inference) -> None:
        reader = _Reader()
        del reader.dataset.info.tables["bboxes"]

        with pytest.raises(ValueError, match="'bboxes'"):
            list(KIND.plan(reader, PARAMS))  # type: ignore[arg-type]

    def test_entities_whose_category_is_not_text_are_refused_before_anything_runs(self, inference: _Inference) -> None:
        """No text field, so `category` would be added — but it
        exists as a number, and every write would have failed, chunk after chunk."""
        from pydantic import create_model

        reader = _Reader()
        reader.dataset.info.tables["entities"] = create_model("E", __base__=Entity, category=(int, 0))

        with pytest.raises(ValueError, match="'category' field that is not text"):
            list(KIND.plan(reader, PARAMS))  # type: ignore[arg-type]

    def test_a_model_the_server_does_not_serve_is_refused_with_those_it_does(self, inference: _Inference) -> None:
        with pytest.raises(ValueError, match="serves yolo"):
            list(KIND.plan(_Reader(), KIND.validate_params({"model": "grounding-dino"})))  # type: ignore[arg-type]


class TestAgainstRealLance:
    """What a detection writes next to the boxes already there: every box the model found."""

    @pytest.fixture
    def scene(self, tmp_path):
        from pixano.datasets import Dataset
        from pixano.datasets.dataset_info import DatasetInfo
        from pixano.schemas import BBox, Entity, Image, Record

        dataset = create_dataset(
            tmp_path / "scene",
            DatasetInfo(id="scene", name="Scene", record=Record, entity=Entity, bbox=BBox, views={"image": Image}),
        )
        dataset.add_records({"records": [Record(id="r1")]})
        # The class field a first detection job gives the entities.
        dataset.ensure_entity_text_field("category")
        return dataset

    @staticmethod
    def _detect(
        scene, found: list[tuple[list[float], str]], job_id: str = "job-1", model: str = "yolo", **params: Any
    ) -> None:
        """A chunk of one medium, `v1`, where the model found these normalised xywh boxes."""
        checked = KIND.validate_params({"model": model, **params})
        writer = JobWriter(
            lambda: scene, "detection", job_id, "model", params={"model": model}, model=ModelIdentity(model)
        )
        KIND.prepare(writer, checked)
        medium = {
            "view_id": "v1",
            "record_id": "r1",
            "boxes": [coords for coords, _ in found],
            "scores": [0.9] * len(found),
            "classes": [name for _, name in found],
        }
        KIND.write(writer, {"media": [medium], "quarantined": [], "processed": {}}, {}, checked)

    @staticmethod
    def _boxes(scene) -> list[tuple[str, str, str]]:
        """Each box's class, the model that found it — none for a person's — and its review status."""
        classes = {entity.id: entity.category for entity in scene.get_data("entities", limit=None)}
        return sorted(
            (classes[box.entity_id], json.loads(box.source_metadata).get("model", ""), box.review_status)
            for box in scene.get_data("bboxes", limit=None)
        )

    # An object of the image, in normalised top-left and size.
    PLACE = [0.0, 0.0, 0.5, 1.0]

    def test_writes_each_box_with_its_object_pending_review(self, scene) -> None:
        self._detect(scene, [(self.PLACE, "car")])

        (box,) = scene.get_data("bboxes", limit=None)
        assert (box.coords, box.format, box.is_normalized, box.confidence) == (self.PLACE, "xywh", True, 0.9)
        assert (box.review_status, box.entity_id) == ("pending", box.id)
        assert self._boxes(scene) == [("car", "yolo", "pending")]

    @pytest.mark.parametrize(
        ("source_type", "status"), [("human", ""), ("model", "accepted")], ids=["drawn", "accepted"]
    )
    @pytest.mark.parametrize("name", ["car", "truck", ""], ids=["same class", "another class", "no class"])
    def test_a_box_over_a_persons_is_written(self, scene, name: str, source_type: str, status: str) -> None:
        """At the very same place: the person compares the two, and chooses."""
        from pixano.schemas import BBox

        scene.add_data("entities", [scene.info.entity(id="persons", record_id="r1", category=name)])
        box = BBox(
            id="persons",
            record_id="r1",
            view_id="v1",
            entity_id="persons",
            coords=self.PLACE,
            format="xywh",
            is_normalized=True,
            source_type=source_type,
            review_status=status,
        )
        scene.add_data("bboxes", [box])
        before = rows_of(scene.path)

        self._detect(scene, [(self.PLACE, "car")])

        assert self._boxes(scene) == sorted([(name, "", status), ("car", "yolo", "pending")])
        assert before <= rows_of(scene.path)

    @pytest.mark.parametrize(
        ("model", "asked"),
        [("yolo", {"box_threshold": 0.4}), ("detr", {})],
        ids=["the same model, asked otherwise", "another model"],
    )
    def test_a_later_job_adds_beside_and_changes_nothing(self, scene, model: str, asked: dict[str, Any]) -> None:
        self._detect(scene, [(self.PLACE, "car"), ([0.6, 0.1, 0.2, 0.2], "dog")])
        before = rows_of(scene.path)

        self._detect(scene, [(self.PLACE, "car")], "job-2", model, **asked)

        assert self._boxes(scene) == sorted(
            [("car", "yolo", "pending"), ("dog", "yolo", "pending"), ("car", model, "pending")]
        )
        assert before <= rows_of(scene.path)

    def test_a_box_names_an_object_of_its_class_whatever_the_order_found(
        self, scene, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The objects are written first. A worker that dies before their boxes leaves them to the next
        attempt, whose model may order two close scores the other way round."""
        cat, dog = ([0.0, 0.0, 0.3, 0.3], "cat"), ([0.6, 0.6, 0.3, 0.3], "dog")
        add = scene.add_missing_data

        def dies_before_the_boxes(table_name: str, data: list[Any]) -> list[Any]:
            if table_name == "bboxes":
                raise RuntimeError("the worker died")
            return add(table_name, data)

        with monkeypatch.context() as dying, pytest.raises(RuntimeError, match="the worker died"):
            dying.setattr(scene, "add_missing_data", dies_before_the_boxes)
            self._detect(scene, [dog, cat])

        self._detect(scene, [cat, dog])

        classes = {entity.id: entity.category for entity in scene.get_data("entities", limit=None)}
        found = [(classes[box.entity_id], box.coords[0]) for box in scene.get_data("bboxes", limit=None)]
        assert sorted(found) == [("cat", 0.0), ("dog", 0.6)]

    def test_a_write_that_fails_on_an_image_lists_the_images_written_before_it(self, scene) -> None:
        """An image whose record was deleted through the application cannot hold an object: it fails the write,
        and the chunk, whose failure records what was listed. Submitted again, the job proposes nothing it wrote
        before twice, and asks again about the images it did not write."""
        from pixano.datasets.utils.errors import DatasetIntegrityError

        images = {"v1": "r1", "v2": "gone", "v3": "r1"}
        found = {"boxes": [self.PLACE], "scores": [0.9], "classes": ["car"]}
        media = [{"view_id": view_id, "record_id": record_id, **found} for view_id, record_id in images.items()]
        requests = {KIND.request_id(PARAMS, view_id): (record_id, view_id) for view_id, record_id in images.items()}
        writer = JobWriter(lambda: scene, "detection", "job-1", "model", model=ModelIdentity("yolo"))

        with pytest.raises(DatasetIntegrityError):
            KIND.write(writer, {"media": media, "quarantined": [], "processed": requests}, {}, PARAMS)

        assert self._boxes(scene) == [("car", "yolo", "pending")]
        assert writer.listed is not None
        assert writer.listed.requests == {KIND.request_id(PARAMS, "v1"): ("r1", "v1")}

    def test_a_job_for_other_classes_keeps_the_boxes_of_the_first(self, scene) -> None:
        """Asked for dogs, then for people and finding none, the second job has nothing to add."""
        self._detect(scene, [(self.PLACE, "dog")], classes=["dog"])

        self._detect(scene, [], "job-2", classes=["person"])

        assert self._boxes(scene) == [("dog", "yolo", "pending")]
