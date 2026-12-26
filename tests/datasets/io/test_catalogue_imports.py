# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Imports into a library that the production database knows (DATA-32, DATA-67, IO-53, IO-54, IO-147)."""

import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from pixano.datasets import Dataset
from pixano.datasets.io import ImportEngine, ImportResult, ImportSpec, ResumeError, SpecValidationError, import_dataset
from pixano.datasets.io import engine as engine_module
from pixano.datasets.io.engine import replay_journals, state_dir
from pixano.datasets.utils.errors import DatasetNotFoundError, LibraryMissingError, NameTakenError
from pixano.db import Catalogue, DatabaseUnreachableError, set_up_default_library
from tests.datasets.io._toy_importer import ToyImporter
from tests.fixtures.deployment import catalogue_of


class _Crash(BaseException):
    """The process stops here: nothing after it runs, not even what cleans up."""


@pytest.fixture
def catalogue(tmp_path: Path) -> Catalogue:
    (tmp_path / "library").mkdir()
    return catalogue_of(tmp_path)


def _import(
    catalogue: Catalogue,
    name: str,
    mode: str = "create",
    records: int = 2,
    namespace: str = "toy",
    create_library: bool = False,
) -> ImportResult:
    spec = ImportSpec.model_validate(
        {
            "dataset": {"name": name, "workspace": "image"},
            "format": "toy",
            "mode": mode,
            "ids": {"namespace": namespace},
        }
    )
    data_dir = catalogue.library_dir.parent
    engine = ImportEngine(data_dir, catalogue, create_library=create_library)
    return import_dataset("unused-source", data_dir, spec, importer=ToyImporter(num_records=records), engine=engine)


def _folders(catalogue: Catalogue) -> set[str]:
    """The folders of the library, without the files of the locks."""
    return {folder.name for folder in catalogue.library_dir.iterdir() if folder.is_dir()}


def _left(catalogue: Catalogue) -> list[str]:
    """What the imports left beside the library."""
    state = state_dir(catalogue.library_dir.parent)
    return sorted(
        str(path.relative_to(state)) for kind in ("journal", "trash", "staging") for path in state.glob(f"{kind}/*")
    )


class TestCreate:
    def test_the_dataset_is_in_the_catalogue_and_its_folder_is_named_after_its_id(self, catalogue: Catalogue) -> None:
        result = _import(catalogue, "My pets", records=3)

        (listed,) = catalogue.list_datasets()
        assert (listed.id, listed.name, listed.num_records) == (result.dataset_id, "My pets", 3)
        assert listed.rel_path == result.dataset_id
        assert _folders(catalogue) == {result.dataset_id}
        assert catalogue.open(listed).open_table("records").count_rows() == 3
        assert _left(catalogue) == []

    def test_names_are_compared_letter_for_letter(self, catalogue: Catalogue) -> None:
        dash, underscore = _import(catalogue, "my-pets", records=2), _import(catalogue, "my_pets", records=3)

        assert dash.dataset_id != underscore.dataset_id
        assert {listed.name: listed.num_records for listed in catalogue.list_datasets()} == {
            "my-pets": 2,
            "my_pets": 3,
        }
        with pytest.raises(NameTakenError):
            _import(catalogue, "my-pets")

    @pytest.mark.parametrize("name", ["\u6570\u636e\u96c6", "***", "a" * 300])
    def test_a_name_need_not_make_the_name_of_a_folder(self, catalogue: Catalogue, name: str) -> None:
        created = _import(catalogue, name, records=2)
        _import(catalogue, name, mode="add", records=3, namespace="more")
        replaced = _import(catalogue, name, mode="overwrite", records=4)

        assert replaced.dataset_id != created.dataset_id
        assert [(listed.name, listed.num_records) for listed in catalogue.list_datasets()] == [(name, 4)]

    @pytest.mark.parametrize("name", [" ", "a\x00b", "a\nb"])
    def test_a_name_that_nobody_can_read_is_refused(self, catalogue: Catalogue, name: str) -> None:
        with pytest.raises(SpecValidationError, match="dataset.name"):
            _import(catalogue, name)

    def test_a_name_that_is_taken_while_the_import_runs_is_refused_at_its_end(
        self, catalogue: Catalogue, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        publish = ImportEngine._publish
        first: list[ImportResult] = []

        def late(self: ImportEngine, *args: object, **options: object) -> Path:
            monkeypatch.setattr(ImportEngine, "_publish", publish)
            first.append(_import(catalogue, "pets", records=5))
            return publish(self, *args, **options)

        monkeypatch.setattr(ImportEngine, "_publish", late)

        with pytest.raises(NameTakenError):
            _import(catalogue, "pets", records=2)

        assert [(listed.id, listed.num_records) for listed in catalogue.list_datasets()] == [(first[0].dataset_id, 5)]
        assert _folders(catalogue) == {first[0].dataset_id}


class TestOverwrite:
    def test_the_new_dataset_takes_the_place_of_the_old_one(self, catalogue: Catalogue) -> None:
        old = _import(catalogue, "pets", records=5)
        opened = catalogue.open(old.dataset_id)

        new = _import(catalogue, "pets", mode="overwrite", records=3)

        assert [(listed.id, listed.num_records) for listed in catalogue.list_datasets()] == [(new.dataset_id, 3)]
        assert _folders(catalogue) == {new.dataset_id}
        assert _left(catalogue) == []
        assert catalogue.find(opened.id) is None

    def test_without_a_dataset_of_this_name_it_creates_one(self, catalogue: Catalogue) -> None:
        other = _import(catalogue, "my_pets")

        new = _import(catalogue, "my-pets", mode="overwrite")

        assert {listed.id for listed in catalogue.list_datasets()} == {other.dataset_id, new.dataset_id}


class TestAdd:
    def test_the_records_go_to_the_dataset_of_this_name(self, catalogue: Catalogue) -> None:
        dash, underscore = _import(catalogue, "my-pets"), _import(catalogue, "my_pets")

        result = _import(catalogue, "my_pets", mode="add", records=3, namespace="more")

        assert result.dataset_id == underscore.dataset_id
        counts = {listed.id: listed.num_records for listed in catalogue.list_datasets()}
        assert counts == {dash.dataset_id: 2, underscore.dataset_id: 5}

    def test_no_dataset_of_this_name_is_refused(self, catalogue: Catalogue) -> None:
        _import(catalogue, "my-pets")

        with pytest.raises(DatasetNotFoundError, match="my_pets"):
            _import(catalogue, "my_pets", mode="add")

        assert len(catalogue.list_datasets()) == 1


class TestCrash:
    """A crash as the dataset is put in the library leaves the old one or the new one, whole, once it is replayed."""

    @pytest.fixture(autouse=True)
    def _nothing_runs_after_a_crash(self, monkeypatch: pytest.MonkeyPatch) -> None:
        settle = engine_module._Publication.settle
        self.crashed = False

        def unless_crashed(publication: object) -> bool:
            if self.crashed:
                raise _Crash
            return settle(publication)

        monkeypatch.setattr(engine_module._Publication, "settle", unless_crashed)

    def _crash(self) -> None:
        self.crashed = True
        raise _Crash

    def _restart(self, catalogue: Catalogue) -> None:
        self.crashed = False
        replay_journals(catalogue.library_dir.parent, catalogue)

    @pytest.mark.parametrize("renames", [0, 1, 2])
    def test_before_the_commit_the_old_dataset_stays(
        self, catalogue: Catalogue, monkeypatch: pytest.MonkeyPatch, renames: int
    ) -> None:
        old = _import(catalogue, "pets", records=5)
        rename = engine_module._rename_with_retry
        done: list[Path] = []

        def crashing(source: Path, target: Path) -> None:
            if len(done) == renames:
                self._crash()
            rename(source, target)
            done.append(target)
            if len(done) == renames == 2:
                self._crash()

        with monkeypatch.context() as patch:
            patch.setattr(engine_module, "_rename_with_retry", crashing)
            with pytest.raises(_Crash):
                _import(catalogue, "pets", mode="overwrite", records=3)
        self._restart(catalogue)

        assert [(listed.id, listed.num_records) for listed in catalogue.list_datasets()] == [(old.dataset_id, 5)]
        assert _folders(catalogue) == {old.dataset_id}
        assert catalogue.open(old.dataset_id).open_table("records").count_rows() == 5
        # What was built is kept, for the import to resume.
        assert [left.split("/")[0] for left in _left(catalogue)] == ["staging"]

    def test_after_the_commit_the_new_dataset_is_there(
        self, catalogue: Catalogue, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        old = _import(catalogue, "pets", records=5)

        with monkeypatch.context() as patch:
            patch.setattr(engine_module._Publication, "_clean_up", lambda publication: self._crash())
            with pytest.raises(_Crash):
                _import(catalogue, "pets", mode="overwrite", records=3)
        assert [left.split("/")[0] for left in _left(catalogue)] == ["journal", "trash"]
        self._restart(catalogue)

        (listed,) = catalogue.list_datasets()
        assert listed.id != old.dataset_id
        assert _folders(catalogue) == {listed.id}
        assert catalogue.open(listed).open_table("records").count_rows() == 3
        assert _left(catalogue) == []

    def test_a_journal_waits_for_a_catalogue_that_does_not_answer(
        self, catalogue: Catalogue, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        with monkeypatch.context() as patch:
            patch.setattr(engine_module._Publication, "_clean_up", lambda publication: self._crash())
            with pytest.raises(_Crash):
                _import(catalogue, "pets")
        self.crashed = False
        left = _left(catalogue)
        assert [path.split("/")[0] for path in left] == ["journal"]

        def unreachable(dataset_id: str) -> None:
            raise DatabaseUnreachableError("no answer")

        with monkeypatch.context() as patch:
            patch.setattr(catalogue, "find", unreachable)
            replay_journals(catalogue.library_dir.parent, catalogue)
        assert _left(catalogue) == left

        replay_journals(catalogue.library_dir.parent, catalogue)
        assert _left(catalogue) == []
        assert len(catalogue.list_datasets()) == 1


@pytest.mark.parametrize("mode", ["create", "overwrite"])
def test_an_engine_takes_the_catalogue_of_its_own_library_only(
    catalogue: Catalogue, tmp_path: Path, mode: str
) -> None:
    """It would put the folder in one library, its row in another, and delete what an overwrite replaces."""
    before = _import(catalogue, "pets", records=3)
    elsewhere = tmp_path / "elsewhere"
    journal = state_dir(elsewhere) / "journal" / "job.json"
    journal.parent.mkdir(parents=True)
    journal.write_text("{}")

    with pytest.raises(ValueError, match="another library"):
        ImportEngine(elsewhere, catalogue)
    with pytest.raises(ValueError, match="another library"):
        replay_journals(elsewhere, catalogue)
    with pytest.raises(ValueError, match="another data directory"):
        import_dataset(
            "unused-source",
            elsewhere,
            ImportSpec.model_validate({"dataset": {"name": "pets"}, "format": "toy", "mode": mode}),
            importer=ToyImporter(num_records=1),
            engine=ImportEngine(tmp_path, catalogue),
        )

    assert catalogue.open(before.dataset_id).open_table("records").count_rows() == 3
    assert [path.name for path in elsewhere.rglob("*") if path.is_file()] == ["job.json"]


def test_an_engine_reaches_its_library_by_any_path(catalogue: Catalogue, tmp_path: Path, monkeypatch) -> None:
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "library").symlink_to(catalogue.library_dir)
    monkeypatch.chdir(tmp_path)

    ImportEngine(tmp_path / "data", catalogue)
    ImportEngine(Path(), catalogue)


@pytest.mark.parametrize("mode", ["create", "overwrite", "add"])
@pytest.mark.parametrize("set_up_by", ["the server", "an import"])
def test_a_library_that_was_lost_is_not_made_again(tmp_path: Path, mode: str, set_up_by: str) -> None:
    """ARCH-63: a new folder in its place would hide the loss, and an overwrite would forget the dataset."""
    catalogue = catalogue_of(tmp_path)
    if set_up_by == "the server":
        set_up_default_library(catalogue._database, catalogue.library_dir)
    kept = _import(catalogue, "pets", create_library=True)
    catalogue.library_dir.rename(tmp_path / "lost")

    with pytest.raises(LibraryMissingError):
        _import(catalogue, "other" if mode == "create" else "pets", mode, create_library=True)

    assert not catalogue.library_dir.exists()
    assert [(listed.id, listed.name) for listed in catalogue.list_datasets()] == [(kept.dataset_id, "pets")]
    (tmp_path / "lost").rename(catalogue.library_dir)
    assert catalogue.open(kept.dataset_id).num_rows == 2


def test_an_import_sets_up_the_library_of_a_new_deployment(tmp_path: Path) -> None:
    catalogue = catalogue_of(tmp_path)
    assert not catalogue.library_dir.exists()

    with pytest.raises(LibraryMissingError):
        _import(catalogue, "pets")
    with pytest.raises(DatasetNotFoundError):
        _import(catalogue, "pets", "add", create_library=True)
    assert not catalogue.library_dir.exists()
    assert not catalogue.is_library_set_up()

    assert _import(catalogue, "pets", create_library=True).dataset_path.is_relative_to(catalogue.library_dir)


def test_a_journal_is_written_whole_or_not_at_all(catalogue: Catalogue, monkeypatch: pytest.MonkeyPatch) -> None:
    """One that is cut could name any folder: none would ever be deleted again."""
    write = Path.write_text

    def cut(path: Path, content: str, **options: str) -> int:
        if path.parent.name != "journal":
            return write(path, content, **options)
        write(path, content[:20], **options)
        raise _Crash

    monkeypatch.setattr(Path, "write_text", cut)
    with pytest.raises(_Crash):
        _import(catalogue, "pets")

    assert not list((state_dir(catalogue.library_dir.parent) / "journal").glob("*.json"))


def test_a_commit_whose_answer_was_lost_is_an_import_that_is_done(
    catalogue: Catalogue, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = _import(catalogue, "pets", records=5)
    adding = Catalogue.adding

    @contextmanager
    def lost(self: Catalogue, *args: object, **options: object) -> Iterator[None]:
        with adding(self, *args, **options):
            yield
        raise DatabaseUnreachableError("the connection was lost")

    monkeypatch.setattr(Catalogue, "adding", lost)

    new = _import(catalogue, "pets", mode="overwrite", records=3)

    assert [(listed.id, listed.num_records) for listed in catalogue.list_datasets()] == [(new.dataset_id, 3)]
    assert new.dataset_id != old.dataset_id
    assert _folders(catalogue) == {new.dataset_id}
    assert _left(catalogue) == []


def test_an_add_that_is_resumed_writes_nothing_into_the_dataset_that_replaced_its_own(catalogue: Catalogue) -> None:
    _import(catalogue, "pets", records=5)
    data_dir = catalogue.library_dir.parent
    cursors: list[dict[str, object]] = []

    def crash(cursor: dict[str, object], counts: dict[str, int]) -> None:
        cursors.append(dict(cursor))
        raise _Crash

    spec = ImportSpec.model_validate(
        {
            "dataset": {"name": "pets", "workspace": "image"},
            "format": "toy",
            "mode": "add",
            "ids": {"namespace": "more"},
        }
    )
    options = {"create_library": False, "flush_rows": 4}
    with pytest.raises(_Crash):
        engine = ImportEngine(data_dir, catalogue, checkpoint=crash, **options)
        import_dataset("unused-source", data_dir, spec, importer=ToyImporter(12), engine=engine, job_id="job-1")
    new = _import(catalogue, "pets", mode="overwrite", records=3)
    before = catalogue.open(new.dataset_id).open_table("records").version

    with pytest.raises(ResumeError):
        import_dataset(
            "unused-source",
            data_dir,
            spec,
            importer=ToyImporter(12),
            engine=ImportEngine(data_dir, catalogue, **options),
            job_id="job-1",
            resume_cursor=cursors[0],
        )

    records = catalogue.open(new.dataset_id).open_table("records")
    assert (records.count_rows(), records.version) == (3, before)
