# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Record-level embedding storage + vector search (no ML model involved)."""

import json
import shutil
import stat
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import patch

import numpy as np
import pytest
from lancedb.db import LanceDBConnection

from pixano.datasets import dataset as dataset_module
from pixano.datasets.dataset import Dataset
from pixano.datasets.dataset_info import DatasetInfo
from pixano.datasets.embedding_spaces import TABLE_PREFIX, AmbiguousModelError
from pixano.datasets.io.testing import create_dataset, is_outdated, open_dataset
from pixano.datasets.utils.errors import DatasetAccessError
from pixano.features import Image, Record
from tests.fixtures.datasets.embeddings import give_dimension


def _bit_vector(i: int, dim: int = 8) -> list[float]:
    return [float((i >> b) & 1) for b in range(dim)]


def _image(image_id: str, record_id: str, name: str = "image") -> Image:
    return Image(id=image_id, record_id=record_id, logical_name=name, uri=f"{image_id}.jpg", width=8, height=8)


@pytest.fixture()
def dataset_with_embeddings() -> Dataset:
    tmp = Path(tempfile.mkdtemp()) / "ds"
    dataset = create_dataset(tmp, DatasetInfo(name="emb", description="d", record=Record, views={"image": Image}))
    dataset.add_records({"records": [Record(id=f"r{i}") for i in range(20)]})
    dataset.add_data("images", [_image(f"img-r{i}", f"r{i}") for i in range(20)], raise_or_warn="none")
    dataset.create_record_embedding_table(dim=8, model_id="test-clip", metric="cosine")
    dataset.add_record_embeddings(
        [{"record_id": f"r{i}", "view_id": f"img-r{i}", "vector": _bit_vector(i)} for i in range(20)]
    )
    dataset.build_record_embedding_index()
    return dataset


class TestRecordEmbeddingStorage:
    def test_space_is_recorded(self, dataset_with_embeddings: Dataset):
        assert dataset_with_embeddings.has_record_embeddings()
        space = dataset_with_embeddings.record_embedding_space()
        assert space["model_id"] == "test-clip"
        assert space["dim"] == 8
        assert space["metric"] == "cosine"

    def test_embedding_table_opens_without_a_model(self, dataset_with_embeddings: Dataset):
        # A plain Embedding table must open with no embedding-function registration.
        table = dataset_with_embeddings.open_table(dataset_with_embeddings.record_embedding_space()["table"])
        assert table.count_rows() == 20

    def test_search_ranks_by_distance(self, dataset_with_embeddings: Dataset):
        records, distances = dataset_with_embeddings.search_records(_bit_vector(5), k=3)
        assert records[0].id == "r5"
        assert distances[0] == pytest.approx(0.0, abs=1e-6)
        assert distances == sorted(distances)

    def test_search_respects_record_id_prefilter(self, dataset_with_embeddings: Dataset):
        records, _ = dataset_with_embeddings.search_records(_bit_vector(5), k=5, record_id_filter=["r1", "r3", "r5"])
        assert {r.id for r in records} <= {"r1", "r3", "r5"}
        assert records[0].id == "r5"

    def test_empty_prefilter_returns_nothing(self, dataset_with_embeddings: Dataset):
        assert dataset_with_embeddings.search_records(_bit_vector(5), k=5, record_id_filter=[]) == ([], [])

    def test_sidecar_persists_across_reopen(self, dataset_with_embeddings: Dataset):
        reopened = open_dataset(dataset_with_embeddings.path)
        assert reopened.has_record_embeddings()
        records, _ = reopened.search_records(_bit_vector(5), k=1)
        assert records[0].id == "r5"

    def test_search_without_embeddings_raises(self):
        tmp = Path(tempfile.mkdtemp()) / "empty"
        dataset = create_dataset(
            tmp, DatasetInfo(name="empty", description="d", record=Record, views={"image": Image})
        )
        assert not dataset.has_record_embeddings()
        with pytest.raises(DatasetAccessError):
            dataset.search_records(_bit_vector(0), k=1)


def _embeddings_table_dir(dataset: Dataset) -> Path:
    return dataset.path / "db" / f"{dataset.record_embedding_space()['table']}.lance"


class TestRecordEmbeddingHealth:
    def test_ready(self, dataset_with_embeddings: Dataset):
        health = dataset_with_embeddings.record_embedding_health()
        assert health["status"] == "ready"
        assert health["model_id"] == "test-clip"
        assert health["rows"] == 20
        assert health["records"] == 20

    def test_absent_without_a_space(self):
        tmp = Path(tempfile.mkdtemp()) / "none"
        dataset = create_dataset(tmp, DatasetInfo(name="none", description="d", record=Record, views={"image": Image}))
        assert dataset.record_embedding_health()["status"] == "absent"

    def test_partial_when_some_media_have_no_vector(self, dataset_with_embeddings: Dataset):
        dataset_with_embeddings.add_records({"records": [Record(id="extra")]})
        dataset_with_embeddings.add_data("images", [_image("img-extra", "extra")], raise_or_warn="none")
        health = dataset_with_embeddings.record_embedding_health()
        assert health["status"] == "partial"
        assert (health["rows"], health["media"], health["records"]) == (20, 21, 21)

    def test_a_record_without_media_does_not_make_it_partial(self, dataset_with_embeddings: Dataset):
        """nuScenes' lidar sweeps hold no image: counting records kept the table "partial" for ever."""
        dataset_with_embeddings.add_records({"records": [Record(id="lidar-only")]})

        assert dataset_with_embeddings.record_embedding_health()["status"] == "ready"

    def test_missing_table_detected(self, dataset_with_embeddings: Dataset):
        # The space remains but the physical table is gone (crashed job / external delete).
        shutil.rmtree(_embeddings_table_dir(dataset_with_embeddings))
        reopened = open_dataset(dataset_with_embeddings.path)
        assert reopened.has_record_embeddings()  # its space still advertises...
        assert reopened.record_embedding_health()["status"] == "missing_table"  # ...health does not

    def test_dim_mismatch_detected(self, dataset_with_embeddings: Dataset):
        held = dataset_with_embeddings.record_embedding_space()
        reopened = give_dimension(dataset_with_embeddings, held["id"], 16)  # stored vectors are dim 8
        assert reopened.record_embedding_health()["status"] == "dim_mismatch"

    def test_empty_table_detected(self):
        tmp = Path(tempfile.mkdtemp()) / "empty_table"
        dataset = create_dataset(tmp, DatasetInfo(name="e", description="d", record=Record, views={"image": Image}))
        dataset.add_records({"records": [Record(id="r0")]})
        dataset.create_record_embedding_table(dim=8, model_id="m")
        assert dataset.record_embedding_health()["status"] == "empty"


class TestDropRecordEmbeddings:
    def test_drop_clears_the_table_and_the_space(self, dataset_with_embeddings: Dataset):
        table_dir = _embeddings_table_dir(dataset_with_embeddings)
        dataset_with_embeddings.drop_record_embeddings()
        assert not dataset_with_embeddings.has_record_embeddings()
        assert open_dataset(dataset_with_embeddings.path).record_embedding_spaces() == []
        assert not table_dir.exists()
        assert dataset_with_embeddings.record_embedding_health()["status"] == "absent"

    def test_drop_is_safe_when_the_table_is_already_gone(self, dataset_with_embeddings: Dataset):
        shutil.rmtree(_embeddings_table_dir(dataset_with_embeddings))
        dataset_with_embeddings.drop_record_embeddings()  # must not raise
        assert not dataset_with_embeddings.has_record_embeddings()

    def test_recompute_after_drop_works(self, dataset_with_embeddings: Dataset):
        dataset_with_embeddings.drop_record_embeddings()
        dataset_with_embeddings.create_record_embedding_table(dim=4, model_id="new-model")
        dataset_with_embeddings.add_record_embeddings(
            [{"record_id": f"r{i}", "view_id": f"img-r{i}", "vector": _bit_vector(i, dim=4)} for i in range(20)]
        )
        health = dataset_with_embeddings.record_embedding_health()
        assert health["status"] == "ready"
        assert health["model_id"] == "new-model"
        assert health["dim"] == 4


class TestMultiMediaRecords:
    """An embedding belongs to a medium, and a record may hold several."""

    @pytest.fixture()
    def six_cameras(self) -> Dataset:
        tmp = Path(tempfile.mkdtemp()) / "cams"
        dataset = create_dataset(tmp, DatasetInfo(name="cams", description="d", record=Record, views={"image": Image}))
        dataset.add_records({"records": [Record(id=f"r{i}") for i in range(10)]})
        cameras = [_image(f"r{i}-cam{c}", f"r{i}", f"cam{c}") for i in range(10) for c in range(6)]
        dataset.add_data("images", cameras, raise_or_warn="none")
        dataset.create_record_embedding_table(dim=8, model_id="test-clip", metric="cosine")
        dataset.add_record_embeddings(
            [
                {"record_id": f"r{i}", "view_id": f"r{i}-cam{c}", "vector": _bit_vector(i * 6 + c + 1)}
                for i in range(10)
                for c in range(6)
            ]
        )
        return dataset

    def test_k_records_are_found_although_each_has_six_vectors(self, six_cameras: Dataset):
        """Asking for k vectors and grouping by record returned about k / 6 records."""
        records, distances = six_cameras.search_records(_bit_vector(1), k=6)

        assert len({record.id for record in records}) == 6
        assert distances == sorted(distances)

    def test_similar_to_a_record_uses_its_closest_medium(self, six_cameras: Dataset):
        own_vectors = [_bit_vector(3 * 6 + c + 1) for c in range(6)]

        records, distances = six_cameras.search_records(own_vectors, k=1)

        assert (records[0].id, distances[0]) == ("r3", pytest.approx(0.0, abs=1e-6))

    def test_rows_that_name_no_medium_do_not_make_it_ready(self, six_cameras: Dataset):
        """Rows written per record, before, inflated the count to "ready"."""
        six_cameras.drop_record_embeddings()
        six_cameras.create_record_embedding_table(dim=8, model_id="test-clip", metric="cosine")
        six_cameras.add_record_embeddings(
            [{"record_id": f"r{i}", "vector": _bit_vector(i + 1)} for i in range(10)]
            + [{"record_id": "r0", "view_id": f"r0-cam{c}", "vector": _bit_vector(c + 1)} for c in range(6)] * 10
        )

        health = six_cameras.record_embedding_health()

        assert (health["status"], health["embedded_media"], health["media"]) == ("partial", 6, 60)

    def test_a_prefilter_smaller_than_k_does_not_widen_to_the_whole_table(self, six_cameras: Dataset):
        """With fewer than k records to find, the search widened up to the table."""
        searches: list[int] = []
        table = six_cameras.open_table(six_cameras.record_embedding_space()["table"])
        real_search = table.search

        def counting_search(*args, **kwargs):
            searches.append(1)
            return real_search(*args, **kwargs)

        table.search = counting_search  # type: ignore[method-assign]
        six_cameras._table_handles[six_cameras.record_embedding_space()["table"]] = table

        records, _ = six_cameras.search_records(_bit_vector(1), k=50, record_id_filter=["r1", "r2"])

        assert {record.id for record in records} == {"r1", "r2"}
        assert len(searches) == 1

    def test_health_counts_media_not_records(self, six_cameras: Dataset):
        health = six_cameras.record_embedding_health()

        assert (health["status"], health["rows"], health["media"], health["records"]) == ("ready", 60, 60, 10)


# A table large enough to train a vector index, in vectors of a modest dimension: the property
# checked is the search's re-ranking, not the speed an index buys.
INDEXED_RECORDS = 2_000
INDEXED_DIM = 32
NEAREST = 10
QUERIES = 20

# The share of the exact nearest records a search through the index must find. An index's training
# is random, and a search reads only some of its partitions, so even re-ranked it can miss one now
# and then: over 30 builds of this fixture it found 99.0% to 100% of them, against 41% at best
# without re-ranking. The floor sits between, far from both.
RECALL_FLOOR = 0.95


@pytest.fixture()
def indexed_dataset() -> tuple[Dataset, np.ndarray]:
    """Records whose vectors gather around a few directions, as images around their subjects, indexed IVF_PQ."""
    rng = np.random.default_rng(7)
    directions = rng.standard_normal((20, INDEXED_DIM))
    vectors = directions[rng.integers(0, 20, INDEXED_RECORDS)] + rng.normal(0.0, 0.3, (INDEXED_RECORDS, INDEXED_DIM))
    vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
    tmp = Path(tempfile.mkdtemp()) / "indexed"
    dataset = create_dataset(tmp, DatasetInfo(name="indexed", description="d", record=Record, views={"image": Image}))
    dataset.add_records({"records": [Record(id=f"r{i}") for i in range(INDEXED_RECORDS)]})
    dataset.create_record_embedding_table(dim=INDEXED_DIM, model_id="test-clip", metric="cosine")
    dataset.add_record_embeddings(
        [{"record_id": f"r{i}", "view_id": f"img-r{i}", "vector": vectors[i].tolist()} for i in range(INDEXED_RECORDS)]
    )
    dataset.build_record_embedding_index()
    table = dataset.open_table(dataset.record_embedding_space()["table"])
    assert [index.index_type for index in table.list_indices() if "vector" in index.columns]
    return dataset, vectors


class TestSearchThroughAVectorIndex:
    def test_it_finds_the_exact_nearest_records(self, indexed_dataset: tuple[Dataset, np.ndarray]):
        """A quantised index ranks roughly: read without re-ranking, IVF_PQ found 38% of them here."""
        dataset, vectors = indexed_dataset
        rng = np.random.default_rng(11)
        found = 0
        for query in vectors[rng.integers(0, INDEXED_RECORDS, QUERIES)]:
            exact = {f"r{i}" for i in np.argsort(vectors @ query)[::-1][:NEAREST]}

            records, _ = dataset.search_records(query.tolist(), k=NEAREST)

            found += len(exact & {record.id for record in records})
        assert found / (QUERIES * NEAREST) >= RECALL_FLOOR


# The second model's dimension: five bits tell the twenty records apart, where four would give two
# of them the same vector.
SIGLIP_DIM = 5
# What a dataset's files are given, so that the application and a worker running as two users share them.
SHARED_PERMISSIONS = 0o644
# A narrower choice of the deployer's, which a rewrite must not undo.
GROUP_PERMISSIONS = 0o640
# A file only its owner reads.
OWNER_ONLY_PERMISSIONS = 0o600


def _two_model_dataset() -> tuple[Dataset, dict[str, Any], dict[str, Any]]:
    """Twenty records, each image embedded by two models: `test-clip` in 8 dimensions, `test-siglip` in 5.

    Returns:
        The dataset, and its two spaces: clip's, the default, then siglip's.
    """
    tmp = Path(tempfile.mkdtemp()) / "two_models"
    dataset = create_dataset(tmp, DatasetInfo(name="two", description="d", record=Record, views={"image": Image}))
    dataset.add_records({"records": [Record(id=f"r{i}") for i in range(20)]})
    dataset.add_data("images", [_image(f"img-r{i}", f"r{i}") for i in range(20)], raise_or_warn="none")
    clip = dataset.ensure_record_embedding_space("test-clip", "ckpt-a", dim=8)
    dataset.add_record_embeddings(
        [{"record_id": f"r{i}", "view_id": f"img-r{i}", "vector": _bit_vector(i)} for i in range(20)], clip["id"]
    )
    siglip = dataset.ensure_record_embedding_space("test-siglip", "ckpt-b", dim=SIGLIP_DIM)
    # The second model sees the records the other way round.
    dataset.add_record_embeddings(
        [
            {"record_id": f"r{i}", "view_id": f"img-r{i}", "vector": _bit_vector(19 - i, dim=SIGLIP_DIM)}
            for i in range(20)
        ],
        siglip["id"],
    )
    return dataset, clip, siglip


class TestSeveralModels:
    """One table per model: two models' vectors side by side, each searched in its own space."""

    def test_each_model_has_its_space_the_first_one_the_default(self):
        dataset, clip, siglip = _two_model_dataset()

        spaces = dataset.record_embedding_spaces()

        assert [(space["model_id"], space["dim"], space["default"]) for space in spaces] == [
            ("test-clip", 8, True),
            ("test-siglip", SIGLIP_DIM, False),
        ]
        assert clip["table"] == f"{TABLE_PREFIX}{clip['id']}"
        assert siglip["table"] == f"{TABLE_PREFIX}{siglip['id']}"
        assert dataset.open_table(siglip["table"]).count_rows() == 20

    def test_a_search_reads_the_model_it_names(self):
        dataset, _, siglip = _two_model_dataset()

        by_clip, _ = dataset.search_records(_bit_vector(3), k=1, model="test-clip")
        by_siglip, _ = dataset.search_records(_bit_vector(3, dim=SIGLIP_DIM), k=1, model="test-siglip")
        by_id, _ = dataset.search_records(_bit_vector(3, dim=SIGLIP_DIM), k=1, model=siglip["id"])
        by_default, _ = dataset.search_records(_bit_vector(3), k=1)

        assert (by_clip[0].id, by_default[0].id) == ("r3", "r3")
        # r16 is the record siglip placed at 3 (19 - 16).
        assert (by_siglip[0].id, by_id[0].id) == ("r16", "r16")

    def test_a_model_the_dataset_holds_no_embeddings_of_is_refused(self):
        dataset, _, _ = _two_model_dataset()

        with pytest.raises(DatasetAccessError, match="no embeddings of model 'dinov2'"):
            dataset.search_records(_bit_vector(3), k=1, model="dinov2")

    def test_the_same_model_keeps_its_space_and_its_vectors(self):
        dataset, clip, _ = _two_model_dataset()

        again = dataset.ensure_record_embedding_space("test-clip", "ckpt-a", dim=8)

        assert again == clip
        assert dataset.open_table(clip["table"]).count_rows() == 20

    def test_recomputing_a_model_from_nothing_empties_only_its_table_and_leaves_the_default(self):
        dataset, clip, siglip = _two_model_dataset()

        recomputed = dataset.create_record_embedding_table(dim=SIGLIP_DIM, model_id="test-siglip", checkpoint="ckpt-b")

        assert recomputed["table"] == siglip["table"]
        assert dataset.open_table(recomputed["table"]).count_rows() == 0
        assert dataset.open_table(clip["table"]).count_rows() == 20
        assert dataset.record_embedding_space()["id"] == clip["id"]

    def test_recomputing_the_default_model_keeps_it_the_default(self):
        dataset, _, _ = _two_model_dataset()

        recomputed = dataset.create_record_embedding_table(dim=8, model_id="test-clip", checkpoint="ckpt-a")

        assert dataset.record_embedding_space()["id"] == recomputed["id"]
        assert dataset.open_table(recomputed["table"]).count_rows() == 0

    def test_recomputing_a_model_that_does_not_tell_its_checkpoint_keeps_the_other_names(self):
        dataset, _, siglip = _two_model_dataset()

        recomputed = dataset.create_record_embedding_table(dim=8, model_id="test-clip")

        assert (recomputed["checkpoint"], dataset.open_table(recomputed["table"]).count_rows()) == ("", 0)
        assert dataset.open_table(siglip["table"]).count_rows() == 20

    def test_another_checkpoint_of_a_name_is_another_space(self):
        dataset, _, _ = _two_model_dataset()

        dataset.ensure_record_embedding_space("test-clip", "ckpt-c", dim=8)

        assert [space["checkpoint"] for space in dataset.record_embedding_spaces()] == ["ckpt-a", "ckpt-b", "ckpt-c"]

    def test_the_very_model_at_another_dimension_is_refused(self):
        dataset, _, _ = _two_model_dataset()

        with pytest.raises(DatasetAccessError, match="of dimension 8, not 16"):
            dataset.ensure_record_embedding_space("test-clip", "ckpt-a", dim=16)

    def test_dropping_one_model_leaves_the_other_and_hands_it_the_default(self):
        dataset, clip, _ = _two_model_dataset()

        dataset.drop_record_embeddings(clip["id"])

        assert clip["table"] not in dataset._db_connection.list_tables().tables
        reopened = open_dataset(dataset.path)
        assert [space["model_id"] for space in reopened.record_embedding_spaces()] == ["test-siglip"]
        assert reopened.record_embedding_space()["model_id"] == "test-siglip"

    def test_a_model_known_by_its_name_and_checkpoint_empties_its_own_embeddings_only(self):
        """Its space keeps its id, its place and the default; only its vectors go."""
        dataset, clip, siglip = _two_model_dataset()

        emptied = dataset.empty_model_record_embeddings("test-siglip", "ckpt-b", index_type="IVF_SQ")

        assert (emptied["id"], emptied["table"], emptied["index_type"]) == (siglip["id"], siglip["table"], "IVF_SQ")
        reopened = open_dataset(dataset.path)
        assert [space["id"] for space in reopened.record_embedding_spaces()] == [clip["id"], siglip["id"]]
        assert reopened.record_embedding_space()["id"] == clip["id"]
        assert reopened.open_table(siglip["table"]).count_rows() == 0
        assert reopened.open_table(clip["table"]).count_rows() == 20

    def test_emptying_a_model_at_the_dimension_its_vectors_have_repairs_a_space_that_records_another(self):
        dataset, clip, _ = _two_model_dataset()
        broken = give_dimension(dataset, clip["id"], 16)
        assert broken.record_embedding_health(clip["id"])["status"] == "dim_mismatch"

        emptied = broken.empty_model_record_embeddings("test-clip", "ckpt-a", dim=8)
        broken.add_record_embeddings(
            [{"record_id": "r1", "view_id": "img-r1", "vector": _bit_vector(1)}], emptied["id"]
        )

        assert (emptied["id"], emptied["dim"]) == (clip["id"], 8)
        assert open_dataset(dataset.path).record_embedding_health(clip["id"])["status"] == "partial"

    def test_emptying_the_default_model_leaves_it_the_default(self):
        dataset, clip, _ = _two_model_dataset()

        dataset.empty_model_record_embeddings("test-clip", "ckpt-a")

        assert open_dataset(dataset.path).record_embedding_space()["id"] == clip["id"]

    def test_a_model_that_does_not_tell_its_checkpoint_never_empties_a_space_that_records_one(self):
        """The weights served now may not be those: the space recorded with its checkpoint is left as it is."""
        dataset, clip, _ = _two_model_dataset()

        with pytest.raises(AmbiguousModelError, match="ckpt-a"):
            dataset.empty_model_record_embeddings("test-clip")

        assert dataset.open_table(clip["table"]).count_rows() == 20
        assert dataset.empty_model_record_embeddings("test-dinov2") is None

    def test_a_model_that_does_not_tell_its_checkpoint_empties_the_space_recorded_without_one(self):
        dataset, _, _ = _two_model_dataset()
        untold = dataset.ensure_record_embedding_space("test-dinov2", "", dim=8)
        dataset.add_record_embeddings(
            [{"record_id": "r1", "view_id": "img-r1", "vector": _bit_vector(1)}], untold["id"]
        )

        emptied = dataset.empty_model_record_embeddings("test-dinov2")

        assert emptied["id"] == untold["id"]
        assert dataset.open_table(untold["table"]).count_rows() == 0

    def test_a_model_a_process_recorded_meanwhile_is_found_and_emptied(self):
        dataset, _, _ = _two_model_dataset()
        open_dataset(dataset.path).upsert_record_embeddings(
            "test-dinov2", "vitb14", [{"id": "d1", "record_id": "r1", "view_id": "img-r1", "vector": _bit_vector(1)}]
        )

        emptied = dataset.empty_model_record_embeddings("test-dinov2", "vitb14")

        assert emptied is not None
        assert dataset.open_table(emptied["table"]).count_rows() == 0

    def test_dropping_a_space_the_dataset_does_not_hold_leaves_it_as_it_is(self):
        dataset, _, _ = _two_model_dataset()
        before = dataset.description

        dataset.drop_record_embeddings("dinov2-00000000")

        assert dataset.description is before
        assert len(dataset.record_embedding_spaces()) == 2

    def test_a_writer_names_a_space_by_its_id_and_never_by_an_empty_one(self):
        dataset, _, _ = _two_model_dataset()

        with pytest.raises(ValueError):
            dataset.drop_record_embeddings("")
        with pytest.raises(ValueError):
            dataset.add_record_embeddings([{"record_id": "r1", "vector": _bit_vector(1)}], "")
        with pytest.raises(ValueError):
            dataset.set_default_record_embedding_space("")
        with pytest.raises(DatasetAccessError, match="no embedding space 'test-siglip'"):
            dataset.set_default_record_embedding_space("test-siglip")

    def test_dropping_every_model_drops_the_tables_that_no_space_names_any_more(self, mocker):
        """A table that could not be dropped with its space is left on disk: DATA-43 lets no other use its name."""
        dataset, clip, _ = _two_model_dataset()
        with mocker.patch.object(LanceDBConnection, "drop_table", side_effect=RuntimeError("corrupt")):
            dataset.drop_record_embeddings(clip["id"])
        mocker.stopall()
        assert clip["table"] in dataset._db_connection.list_tables().tables

        dataset.drop_record_embeddings()

        tables = dataset._db_connection.list_tables().tables
        assert not [name for name in tables if name.startswith("embeddings")]
        assert {"records", "images"} <= set(tables)

    def test_a_table_that_cannot_be_dropped_is_no_space_of_the_dataset_any_more(self, mocker):
        dataset, clip, _ = _two_model_dataset()
        with dataset.write_lock():
            mocker.patch.object(type(dataset._db_connection), "drop_table", side_effect=RuntimeError("corrupt"))

        dataset.drop_record_embeddings(clip["id"])

        assert [space["model_id"] for space in open_dataset(dataset.path).record_embedding_spaces()] == ["test-siglip"]

    def test_another_model_can_be_the_default(self):
        dataset, _, siglip = _two_model_dataset()

        dataset.set_default_record_embedding_space(siglip["id"])

        assert open_dataset(dataset.path).record_embedding_space()["model_id"] == "test-siglip"
        assert not is_outdated(dataset)

    def test_health_is_each_models(self):
        dataset, _, _ = _two_model_dataset()

        health = dataset.record_embedding_health("test-siglip")

        assert (health["status"], health["model_id"], health["dim"], health["embedded_media"]) == (
            "ready",
            "test-siglip",
            SIGLIP_DIM,
            20,
        )
        assert dataset.record_embedding_health("dinov2")["status"] == "absent"

    def test_a_model_another_process_adds_makes_the_dataset_stale(self):
        dataset, _, _ = _two_model_dataset()
        assert not is_outdated(dataset)

        open_dataset(dataset.path).ensure_record_embedding_space("test-dinov2", "vitb14", dim=8)

        assert is_outdated(dataset)
        assert len(open_dataset(dataset.path).record_embedding_spaces()) == 3

    def test_the_last_models_embeddings_another_process_drops_make_the_dataset_stale(self):
        dataset, _, _ = _two_model_dataset()

        open_dataset(dataset.path).drop_record_embeddings()

        assert is_outdated(dataset)

    def test_a_write_keeps_the_spaces_another_process_added_meanwhile(self):
        dataset, clip, _ = _two_model_dataset()
        open_dataset(dataset.path).ensure_record_embedding_space("test-dinov2", "vitb14", dim=8)

        # This instance still holds two spaces: its writes start from the rows, not from them.
        dataset.ensure_record_embedding_space("test-other", "v1", dim=8)
        dataset.drop_record_embeddings(clip["id"])

        assert [space["model_id"] for space in open_dataset(dataset.path).record_embedding_spaces()] == [
            "test-siglip",
            "test-dinov2",
            "test-other",
        ]

    def test_a_write_after_the_description_changed_never_hides_the_embeddings_tables_from_a_reader(self, mocker):
        dataset, clip, siglip = _two_model_dataset()
        open_dataset(dataset.path).add_constraint("records", "status", ["set by another process"])
        declared_meanwhile: list[bool] = []
        built = dataset_module.build_record_embedding_schema

        def building(dim: int) -> type:
            # What a search on another thread sees while this write refreshes the dataset.
            declared_meanwhile.append(clip["table"] in dataset.info.tables)
            return built(dim)

        dataset._embedding_schemas.clear()
        mocker.patch.object(dataset_module, "build_record_embedding_schema", side_effect=building)

        dataset.set_default_record_embedding_space(siglip["id"])

        assert declared_meanwhile and all(declared_meanwhile)
        assert dataset.features_values.by_table()["records"][0].values == ["set by another process"]
        assert {clip["table"], siglip["table"]} <= set(dataset.info.tables)

    def test_a_space_whose_table_went_missing_gets_an_empty_one_back(self):
        dataset, _, siglip = _two_model_dataset()
        with dataset.write_lock():
            dataset._db_connection.drop_table(siglip["table"])

        dataset.ensure_record_embedding_space("test-siglip", "ckpt-b", dim=SIGLIP_DIM)

        assert dataset.open_table(siglip["table"]).count_rows() == 0

    def test_deleting_a_record_deletes_its_vectors_of_every_model(self):
        dataset, clip, siglip = _two_model_dataset()

        dataset.delete_records(["r3"])

        for space in (clip, siglip):
            assert dataset.open_table(space["table"]).count_rows("record_id = 'r3'") == 0
            assert dataset.open_table(space["table"]).count_rows() == 19


class TestWritingAModelsVectors:
    """A writer that knows its model, not its space: found or created, and written, under one lock."""

    @staticmethod
    def _rows(*indexes: int, dim: int = 8) -> list[dict[str, Any]]:
        return [
            {"id": f"e-r{i}", "record_id": f"r{i}", "view_id": f"img-r{i}", "vector": _bit_vector(i, dim=dim)}
            for i in indexes
        ]

    def test_creates_the_space_and_replaces_rows_by_id(self):
        dataset, _, _ = _two_model_dataset()

        dataset.upsert_record_embeddings("test-dinov2", "vitb14", self._rows(1, 2))
        space = dataset.upsert_record_embeddings("test-dinov2", "vitb14", self._rows(2, 3))

        assert space["model_id"] == "test-dinov2"
        assert dataset.open_table(space["table"]).count_rows() == 3

    def test_a_space_another_process_deleted_is_created_again_not_written_from_what_was_read(self):
        """The writer's instance still holds the space: written into from it, the rows would land nowhere."""
        dataset, _, siglip = _two_model_dataset()
        open_dataset(dataset.path).drop_record_embeddings(siglip["id"])

        space = dataset.upsert_record_embeddings("test-siglip", "ckpt-b", self._rows(1, dim=SIGLIP_DIM))

        assert dataset.open_table(space["table"]).count_rows() == 1
        assert [s["model_id"] for s in open_dataset(dataset.path).record_embedding_spaces()] == [
            "test-clip",
            "test-siglip",
        ]

    def test_a_space_another_process_created_is_written_into_not_created_twice(self):
        dataset, _, _ = _two_model_dataset()
        open_dataset(dataset.path).upsert_record_embeddings("test-dinov2", "vitb14", self._rows(1))

        space = dataset.upsert_record_embeddings("test-dinov2", "vitb14", self._rows(2))

        assert dataset.open_table(space["table"]).count_rows() == 2
        assert len(open_dataset(dataset.path).record_embedding_spaces()) == 3

    def test_a_writer_that_does_not_tell_its_checkpoint_never_guesses_between_two(self):
        dataset, _, _ = _two_model_dataset()
        dataset.ensure_record_embedding_space("test-clip", "ckpt-c", dim=8)

        with pytest.raises(AmbiguousModelError, match="ckpt-a, ckpt-c"):
            dataset.upsert_record_embeddings("test-clip", "", self._rows(1))
        with pytest.raises(AmbiguousModelError):
            dataset.empty_model_record_embeddings("test-clip")
        with pytest.raises(AmbiguousModelError):
            dataset.create_record_embedding_table(dim=8, model_id="test-clip")

    def test_a_writer_that_does_not_tell_its_checkpoint_writes_into_the_one_space_of_its_name(self):
        dataset, clip, _ = _two_model_dataset()

        space = dataset.upsert_record_embeddings("test-clip", "", self._rows(1))

        assert space["id"] == clip["id"]

    def test_no_row_is_refused(self):
        dataset, _, _ = _two_model_dataset()

        with pytest.raises(ValueError, match="No vector"):
            dataset.upsert_record_embeddings("test-clip", "ckpt-a", [])
