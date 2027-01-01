# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Making an empty dataset of images, then filling it, through the API (API-96, API-103, DATA-80, IO-151)."""

import json
import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx import Response

from pixano.api.settings import Settings
from pixano.datasets import Dataset
from pixano.datasets.io import ImportSpec, export_dataset
from pixano.datasets.io.testing import import_dataset
from pixano.datasets.utils.errors import NameTakenError
from pixano.db import Catalogue
from tests.assets.sample_data.metadata import IMAGE_JPG_ASSET_URL
from tests.fixtures.deployment import catalogue_of, deploy


@pytest.fixture
def library(tmp_path: Path) -> Path:
    library = tmp_path / "data" / "library"
    library.mkdir(parents=True)
    return library


@pytest.fixture
def client(library: Path) -> TestClient:
    return TestClient(deploy(Settings(data_dir=str(library.parent))))


def _create(client: TestClient, name: str = "pets", **fields: Any) -> Response:
    return client.post("/datasets", json={"name": name, "holds": "images", **fields})


def _folders(library: Path) -> list[str]:
    return [path.name for path in library.iterdir() if path.is_dir()]


def _assert_nothing_was_made(client: TestClient, library: Path) -> None:
    assert client.get("/datasets").json() == []
    assert list(library.iterdir()) == []


# ----------------------------------------------------------------------
# What a creation answers
# ----------------------------------------------------------------------


def test_the_answer_is_the_description_of_the_dataset(client: TestClient, library: Path) -> None:
    created = _create(client, "Mes chats, \u732b", description="Every cat of the street.\nSecond line.")

    assert created.status_code == 201, created.text
    dataset = created.json()
    assert dataset["name"] == "Mes chats, \u732b"
    assert dataset["description"] == "Every cat of the street.\nSecond line."
    assert (dataset["num_records"], dataset["workspace"], dataset["preview"]) == (0, "image", "")
    assert dataset["views"] == {"image": {"base": "Image", "fields": {}}}
    assert dataset["entity"] == {"base": "Entity", "fields": {}}
    assert "collection" in dataset
    assert dataset["collection"] is None
    assert client.get(f"/datasets/{dataset['id']}/info").json() == dataset
    assert client.get("/datasets").json() == [dataset]
    assert client.get(f"/datasets/{dataset['id']}").json()["info"] == dataset
    # Its folder has the name of its ID, and nothing else of the library is a dataset.
    assert _folders(library) == [dataset["id"]]


def test_only_a_name_and_what_it_holds_are_asked(client: TestClient) -> None:
    dataset = _create(client).json()

    assert dataset["description"] == ""
    assert dataset["entity"]["fields"] == {}


def test_a_dataset_that_holds_nothing_answers_every_list(client: TestClient) -> None:
    id = _create(client, attributes=[{"name": "category", "type": "str"}]).json()["id"]

    for route in ("records", "images", "entities", "bboxes", "masks", "multi-paths", "keypoints"):
        page = client.get(f"/datasets/{id}/{route}")
        assert (page.status_code, page.json()["items"], page.json()["total"]) == (200, [], 0), route
    for route in (f"{id}/stats", f"{id}/overview", f"{id}/filters", f"info/{id}/splits"):
        assert client.get(f"/datasets/{route}").status_code == 200, route


# ----------------------------------------------------------------------
# What is refused, with nothing made
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        {"holds": "images"},
        {"name": "pets"},
        {"name": "pets", "holds": "episodes"},
        {"name": "pets", "holds": "videos"},
        {"name": "pets", "holds": ["images"]},
        {"name": "pets", "holds": "images", "annotations": ["bbox"]},
        {"name": "pets", "holds": "images", "tools": ["box"]},
        {"name": "pets", "holds": "images", "id": "mine"},
        {"name": 3, "holds": "images"},
        {"name": "", "holds": "images"},
        {"name": "   ", "holds": "images"},
        {"name": "a" * 129, "holds": "images"},
        {"name": "two\nlines", "holds": "images"},
        {"name": "a\u0000b", "holds": "images"},
        {"name": "a\u0085b", "holds": "images"},
        {"name": "cut \ud83d", "holds": "images"},
        {"name": "pets", "holds": "images", "description": "a\u0000b"},
        {"name": "pets", "holds": "images", "description": "cut \ud83d"},
        {"name": "cut \ud83d"},
        {"name": "pets", "holds": "cut \ud83d"},
        {"name": "pets", "holds": "images", "cut \ud83d": 1},
        {"name": float("nan"), "holds": "images"},
        {"name": "pets", "holds": [float("inf")]},
        {"name": "pets", "holds": "images", "attributes": [{"name": "cut \ud83d", "type": "str"}]},
        {"name": "pets", "holds": "images", "attributes": [{"name": "fine", "type": "cut \ud83d"}]},
    ],
    ids=lambda body: json.dumps(body)[:60],
)
def test_a_request_that_is_wrong_is_answered_422(client: TestClient, library: Path, body: dict[str, Any]) -> None:
    # Written here, since the client refuses to send half of a character, which JSON can spell.
    answer = client.post("/datasets", content=json.dumps(body), headers={"content-type": "application/json"})

    assert answer.status_code == 422, answer.text
    assert answer.json()["detail"]
    _assert_nothing_was_made(client, library)


@pytest.mark.parametrize("name", ["a", "a" * 128, "\U0001f431" * 128, " pets ", "***", "e\u0301"])
def test_any_other_name_is_taken_as_it_is(client: TestClient, name: str) -> None:
    created = _create(client, name)

    assert created.status_code == 201, created.text
    assert created.json()["name"] == name


@pytest.mark.parametrize(
    "attribute",
    [
        {"name": "category"},
        {"type": "str"},
        {"name": "category", "type": "bytes"},
        {"name": "category", "type": "text"},
        {"name": "category", "type": "str", "required": True},
        {"name": "category", "type": "str", "default": ""},
        {"name": "category", "type": "str", "collection": "yes"},
        {"name": "", "type": "str"},
        {"name": "Category", "type": "str"},
        {"name": "1st", "type": "str"},
        {"name": "_category", "type": "str"},
        {"name": "the category", "type": "str"},
        {"name": "cat-egory", "type": "str"},
        {"name": "cat\u00e9gorie", "type": "str"},
        {"name": "category\n", "type": "str"},
        {"name": "a" * 64, "type": "str"},
    ],
    ids=str,
)
def test_an_attribute_that_is_wrong_is_answered_422(
    client: TestClient, library: Path, attribute: dict[str, Any]
) -> None:
    answer = _create(client, attributes=[{"name": "fine", "type": "str"}, attribute])

    assert answer.status_code == 422, answer.text
    _assert_nothing_was_made(client, library)


@pytest.mark.parametrize(
    ("names", "said"),
    [
        (["record_id"], "already have a field named 'record_id'"),
        (["parent_id"], "already have a field named 'parent_id'"),
        (["copy"], "Pixano keeps the name 'copy'"),
        (["model_config"], "Pixano keeps the name 'model_config'"),
        (["run_id"], "Pixano keeps the name 'run_id'"),
        (["created_by"], "Pixano keeps the name 'created_by'"),
        (["created_at"], "'created_at'"),
        (["updated_at"], "'updated_at'"),
        (["category", "breed", "category"], "Two attributes are named 'category'"),
    ],
)
def test_an_attribute_whose_name_is_taken_is_answered_409(
    client: TestClient, library: Path, names: list[str], said: str
) -> None:
    answer = _create(client, attributes=[{"name": name, "type": "str"} for name in names])

    assert answer.status_code == 409, answer.text
    assert answer.json()["detail"]["code"] == "attribute_name_taken"
    assert said in answer.json()["detail"]["message"]
    _assert_nothing_was_made(client, library)


def test_a_library_that_is_lost_is_not_made_again(client: TestClient, library: Path) -> None:
    library.rmdir()

    assert _create(client).status_code == 503
    assert not library.exists()


def test_a_library_on_s3_takes_no_new_dataset(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from s3path import S3Path

    monkeypatch.setattr(client.app.state.catalogue, "library_dir", S3Path("/bucket/library"))  # type: ignore[attr-defined]

    answer = _create(client)

    assert answer.status_code == 400
    assert "local library" in answer.json()["detail"]


# ----------------------------------------------------------------------
# One name, one dataset
# ----------------------------------------------------------------------


def test_names_are_compared_letter_for_letter(client: TestClient) -> None:
    assert [_create(client, name).status_code for name in ("my-pets", "my_pets", "My-pets")] == [201, 201, 201]

    refused = _create(client, "my-pets")

    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "name_taken"
    assert "my-pets" in refused.json()["detail"]["message"]


def test_of_two_creations_at_once_one_is_made(
    client: TestClient, library: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Neither sees the other when it looks for the name: the catalogue alone decides, as each is committed."""
    both_looked = Barrier(2)
    find_by_name = Catalogue.find_by_name

    def find_then_wait(self: Catalogue, name: str) -> Any:
        found = find_by_name(self, name)
        if found is None:
            both_looked.wait(timeout=30)
        return found

    monkeypatch.setattr(Catalogue, "find_by_name", find_then_wait)
    with ThreadPoolExecutor(2) as people:
        answers = [future.result() for future in [people.submit(_create, client) for _ in range(2)]]

    made, refused = sorted(answers, key=lambda answer: answer.status_code)
    assert (made.status_code, refused.status_code) == (201, 409)
    assert refused.json()["detail"]["code"] == "name_taken"
    assert [dataset["id"] for dataset in client.get("/datasets").json()] == [made.json()["id"]]
    assert _folders(library) == [made.json()["id"]]


def test_a_creation_and_an_import_that_cross_make_one_dataset(
    client: TestClient, library: Path, source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The person makes the dataset while the import, which found the name free, copies its images."""
    create, made = Dataset.create, []

    def create_after_the_person(path: Path, info: Any) -> Dataset:
        monkeypatch.setattr(Dataset, "create", create)
        made.append(_create(client))
        return create(path, info)

    monkeypatch.setattr(Dataset, "create", create_after_the_person)
    with pytest.raises(NameTakenError):
        import_dataset(source, library.parent, ImportSpec.model_validate({"dataset": {"name": "pets"}}))

    assert made[0].status_code == 201
    (listed,) = client.get("/datasets").json()
    assert (listed["id"], listed["num_records"]) == (made[0].json()["id"], 0)


def test_a_creation_whose_commit_fails_leaves_nothing(
    client: TestClient, library: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*args: Any, **options: Any) -> None:
        raise OSError("no space left on device")

    monkeypatch.setattr("pixano.db.catalogue.make_preview", fail)
    with pytest.raises(OSError, match="no space"):
        _create(client)

    assert client.get("/datasets").json() == []
    assert _folders(library) == []


def test_a_creation_whose_answer_was_lost_is_kept(
    client: TestClient, library: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The commit is made, and the connection breaks before it says so: the dataset is in the library."""
    enter_library = Dataset.enter_library

    def break_down(self: Dataset, *args: Any) -> None:
        monkeypatch.setattr(Dataset, "enter_library", enter_library)
        raise ConnectionError("the connection is lost")

    monkeypatch.setattr(Dataset, "enter_library", break_down)

    created = _create(client)

    assert created.status_code == 201
    assert _folders(library) == [created.json()["id"]]
    assert client.get(f"/datasets/{created.json()['id']}/records").json()["total"] == 0


# ----------------------------------------------------------------------
# The attributes
# ----------------------------------------------------------------------

ATTRIBUTES: dict[str, tuple[str, bool, Any]] = {
    "category": ("str", False, "cat"),
    "legs": ("int", False, 4),
    "weight": ("float", False, 3.5),
    "tame": ("bool", False, True),
    "tags": ("str", True, ["a", "b"]),
    "sizes": ("int", True, [1, 2]),
    "ratios": ("float", True, [0.5]),
    "flags": ("bool", True, [True, False]),
    # Words that SQL and Python keep.
    "order": ("str", False, "first"),
    "class": ("str", False, "mammal"),
    "a" * 63: ("str", False, "long"),
}


@pytest.fixture
def filled(client: TestClient, source: Path) -> tuple[str, str]:
    """A dataset with each attribute, which holds one image: its ID, and that of its record."""
    attributes = [{"name": name, "type": type, "collection": many} for name, (type, many, _) in ATTRIBUTES.items()]
    created = _create(client, attributes=attributes)
    assert created.status_code == 201, created.text
    _add(client, source)
    id = created.json()["id"]
    return id, client.get(f"/datasets/{id}/records").json()["items"][0]["id"]


def test_each_attribute_is_in_the_schema_and_may_be_null(client: TestClient, filled: tuple[str, str]) -> None:
    fields = client.get(f"/datasets/{filled[0]}/info").json()["entity"]["fields"]

    assert fields == {
        name: {"type": type, "collection": many, "nullable": True, "required": False, "default": None}
        for name, (type, many, _) in ATTRIBUTES.items()
    }


def test_an_object_without_a_value_holds_null(client: TestClient, filled: tuple[str, str]) -> None:
    """Never an empty text, 0 or false, which would read as an answer (DATA-80)."""
    id, record_id = filled
    values = {name: value for name, (_, _, value) in ATTRIBUTES.items()}
    empty = {"category": "", "legs": 0, "weight": 0.0, "tame": False, "tags": []}
    for entity_id, given in (("none", {}), ("all", values), ("empty", empty), ("null", {"category": None})):
        created = client.post(f"/datasets/{id}/entities", json={"id": entity_id, "record_id": record_id, **given})
        assert created.status_code == 201, created.text

    entities = {entity["id"]: entity for entity in client.get(f"/datasets/{id}/entities").json()["items"]}

    held = {entity_id: {name: entity[name] for name in ATTRIBUTES} for entity_id, entity in entities.items()}
    nothing = dict.fromkeys(ATTRIBUTES)
    assert held == {"none": nothing, "all": values, "empty": {**nothing, **empty}, "null": nothing}


def test_an_object_that_had_no_value_takes_one(client: TestClient, filled: tuple[str, str]) -> None:
    id, record_id = filled
    client.post(f"/datasets/{id}/entities", json={"id": "e", "record_id": record_id})

    changed = client.put(f"/datasets/{id}/entities/e", json={"category": "cat", "tame": False})

    assert changed.status_code == 200, changed.text
    entity = client.get(f"/datasets/{id}/entities/e").json()
    assert (entity["category"], entity["tame"], entity["legs"]) == ("cat", False, None)


@pytest.mark.parametrize(
    ("type", "many", "value"),
    [("str", False, "seen"), ("int", False, 7), ("float", False, 1.5), ("bool", False, True), ("str", True, ["a"])],
)
def test_a_name_that_pixano_uses_elsewhere_holds_what_a_person_enters(
    client: TestClient, library: Path, source: Path, tmp_path: Path, type: str, many: bool, value: Any
) -> None:
    """The entities have no such field, so a person can have it (DATA-80), whatever it is for in another table: a
    reference, the bytes of an image, a column that every table has indexed."""
    names = ["object_id", "tracklet_id", "frame_id", "blob", "raw_bytes", "preview", "status", "split", "logical_name"]
    created = _create(client, attributes=[{"name": name, "type": type, "collection": many} for name in names])
    id = created.json()["id"]
    _add(client, source)
    record_id = client.get(f"/datasets/{id}/records").json()["items"][0]["id"]
    entered = dict.fromkeys(names, value)

    for entity_id, given in (("all", entered), ("none", {})):
        answer = client.post(f"/datasets/{id}/entities", json={"id": entity_id, "record_id": record_id, **given})
        assert answer.status_code == 201, answer.text

    entities = {entity["id"]: entity for entity in client.get(f"/datasets/{id}/entities").json()["items"]}
    assert {name: entities["all"][name] for name in names} == entered
    assert {name: entities["none"][name] for name in names} == dict.fromkeys(names)
    export_dataset(catalogue_of(library.parent).open(id), tmp_path / "out")
    assert '"raw_bytes"' in (tmp_path / "out" / "default" / "metadata.jsonl").read_text()


def test_a_list_of_numbers_named_vector_is_a_list_like_another(client: TestClient, source: Path) -> None:
    """LanceDB takes a column of this name for an embedding: never null, and of one length."""
    id = _create(client, attributes=[{"name": "vector", "type": "float", "collection": True}]).json()["id"]
    _add(client, source)
    record_id = client.get(f"/datasets/{id}/records").json()["items"][0]["id"]
    entered = {"none": None, "one": [0.5], "three": [0.5, -0.0, 2.0], "empty": []}

    for entity_id, value in entered.items():
        given = {} if value is None else {"vector": value}
        answer = client.post(f"/datasets/{id}/entities", json={"id": entity_id, "record_id": record_id, **given})
        assert answer.status_code == 201, answer.text
    changed = client.put(f"/datasets/{id}/entities/one", json={"vector": [1.0, 2.0]})

    assert changed.status_code == 200, changed.text
    entities = client.get(f"/datasets/{id}/entities").json()["items"]
    assert {entity["id"]: entity["vector"] for entity in entities} == {**entered, "one": [1.0, 2.0]}


# ----------------------------------------------------------------------
# Filling it, without an annotation type
# ----------------------------------------------------------------------


@pytest.fixture
def source(tmp_path: Path) -> Path:
    """A folder that holds one image."""
    folder = tmp_path / "source"
    folder.mkdir()
    shutil.copy(IMAGE_JPG_ASSET_URL, folder / "a.jpg")
    return folder


def _add(client: TestClient, source: Path) -> dict[str, Any]:
    """Analyze a folder and add it to the dataset, as a client that declares nothing does; the plan."""
    spec = {"dataset": {"name": "pets"}, "mode": "add"}
    analyzed = client.post("/io/analyze", json={"source": str(source), "spec": spec, "save_plan": True})
    assert analyzed.status_code == 200, analyzed.text
    plan = analyzed.json()
    started = client.post("/io/imports", json={"plan_id": plan["plan_id"], "spec": spec})
    assert started.status_code == 202, started.text
    job = started.json()
    while job["status"] in ("pending", "running"):
        time.sleep(0.05)
        job = client.get(f"/io/jobs/{job['job_id']}").json()
    assert job["status"] == "done", job["error"]
    return plan


def test_folders_of_images_bring_no_view_of_their_own(client: TestClient, tmp_path: Path) -> None:
    id = _create(client).json()["id"]
    before = client.get(f"/datasets/{id}/info").json()
    for folder, name in (("cats", "a"), ("cats", "b"), ("dogs", "a")):
        (tmp_path / "pets" / folder).mkdir(parents=True, exist_ok=True)
        shutil.copy(IMAGE_JPG_ASSET_URL, tmp_path / "pets" / folder / f"{name}.jpg")

    plan = _add(client, tmp_path / "pets")

    assert set(plan["inferred_schema"]["views"]) == {"image"}
    assert plan["splits"] == {"cats": 2, "dogs": 1}
    images = client.get(f"/datasets/{id}/images").json()["items"]
    assert [image["logical_name"] for image in images] == ["image"] * 3
    after = client.get(f"/datasets/{id}/info").json()
    assert after["num_records"] == 3
    assert after["preview"]
    assert (after["views"], after["entity"], after["id"]) == (before["views"], before["entity"], before["id"])


def test_images_never_go_to_another_dataset_that_took_the_name(
    client: TestClient, library: Path, source: Path
) -> None:
    """As a person reviews the plan, someone replaces the dataset by another of the same name (IO-150)."""
    chosen = _create(client).json()["id"]
    spec = {"dataset": {"name": "pets"}, "mode": "add"}
    plan = client.post("/io/analyze", json={"source": str(source), "spec": spec, "save_plan": True}).json()
    assert plan["dataset_id"] == chosen
    catalogue = catalogue_of(library.parent)
    import_dataset(source, library.parent, ImportSpec.model_validate({**spec, "mode": "overwrite"}))
    other = catalogue.resolve("pets")
    assert other.id != chosen

    job = client.post("/io/imports", json={"plan_id": plan["plan_id"], "spec": spec}).json()
    while job["status"] in ("pending", "running"):
        time.sleep(0.05)
        job = client.get(f"/io/jobs/{job['job_id']}").json()

    assert (job["status"], job["error"]["type"]) == ("error", "PlanMismatchError")
    assert "'pets'" in job["error"]["message"]
    assert client.get(f"/datasets/{other.id}/info").json()["num_records"] == 1


def test_a_plan_for_no_dataset_can_be_saved_and_starts_nothing(client: TestClient, source: Path) -> None:
    spec = {"dataset": {"name": "pets"}, "mode": "add"}

    plan = client.post("/io/analyze", json={"source": str(source), "spec": spec, "save_plan": True}).json()
    started = client.post("/io/imports", json={"plan_id": plan["plan_id"], "spec": spec})

    assert (plan["dataset_id"], list(plan["report"]["findings"])) == ("", ["dataset_not_found"])
    assert started.status_code == 404
    assert "'pets'" in started.json()["detail"]
    assert client.get("/io/jobs").json() == []


def test_another_process_finds_the_dataset_as_it_was_made(client: TestClient, library: Path) -> None:
    created = _create(client, attributes=[{"name": "tags", "type": "str", "collection": True}]).json()

    entity = catalogue_of(library.parent).open(created["id"]).info.entity

    assert entity is not None
    assert entity(id="e").tags is None
