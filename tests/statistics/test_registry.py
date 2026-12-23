# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The library's registry of statistics: composed once, kept for every dataset."""

import hashlib
import itertools
import logging
import shutil
import threading
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from pathlib import Path
from types import ModuleType

import lancedb
import pyarrow as pa
import pytest
from lancedb.table import LanceTable

from pixano.datasets import Dataset, DatasetInfo
from pixano.datasets.utils import lance
from pixano.datasets.utils.errors import LibraryMissingError
from pixano.schemas import Record
from pixano.statistics import definitions as definitions_module
from pixano.statistics import registry as registry_module
from pixano.statistics.definitions import (
    AttributeFilter,
    StatisticAggregation,
    StatisticChoices,
    StatisticLevel,
    StatisticMeasure,
    define_statistic,
)
from pixano.statistics.registry import _SCHEMA, DEFINITIONS_TABLE, LIBRARY_STORE_DIR, StatisticRegistry, _row_of
from tests.fixtures.steps import run_until


def _count(level: StatisticLevel = StatisticLevel.RECORD, **changes) -> StatisticChoices:
    return StatisticChoices(level=level, element="bbox", measure=StatisticMeasure.COUNT, **changes)


#: A statistic of the name that `_count` gives.
BOXES = define_statistic(_count(), label="Boxes")


def _store(library: Path) -> lancedb.table.Table:
    return lancedb.connect(library / LIBRARY_STORE_DIR).open_table(DEFINITIONS_TABLE)


class TestRegistry:
    def test_an_empty_library_has_none_and_creates_nothing(self, tmp_path: Path) -> None:
        assert StatisticRegistry(tmp_path).definitions() == []
        assert not (tmp_path / LIBRARY_STORE_DIR).exists()

    def test_a_library_lost_while_a_statistic_waits_is_not_made_again(self, tmp_path: Path) -> None:
        """Another request adds a statistic, and the library goes before it is done (ARCH-63)."""
        library = tmp_path / "library"
        library.mkdir()
        registry = StatisticRegistry(library)
        with ThreadPoolExecutor(max_workers=1) as pool:
            with registry._adding:
                waiting = pool.submit(registry.add, define_statistic(_count(), label="Boxes"))
                with pytest.raises(FuturesTimeoutError):
                    waiting.result(timeout=0.3)
                library.rename(tmp_path / "lost")

            with pytest.raises(LibraryMissingError):
                waiting.result(timeout=10)
        assert not library.exists()

    @pytest.mark.parametrize("module", [registry_module, lance], ids=["registry", "connection"])
    def test_nor_one_that_goes_before_any_line(self, tmp_path: Path, module: ModuleType) -> None:
        steps = 0
        for steps in itertools.count(1):
            library = tmp_path / str(steps) / "library"
            library.mkdir(parents=True)
            registry = StatisticRegistry(library)
            if not run_until(module, steps, lambda library=library: shutil.rmtree(library), registry.add, BOXES):
                break
            assert not library.exists(), f"made again when it goes before line {steps}"
        assert steps > 5

    @pytest.mark.parametrize("module", [registry_module, lance], ids=["registry", "connection"])
    @pytest.mark.parametrize("empty", [True, False], ids=["the first one", "another one"])
    def test_a_library_that_takes_its_place_keeps_one_statistic_of_each_name(
        self, tmp_path: Path, module: ModuleType, empty: bool
    ) -> None:
        """The name was checked in the library that was there before (JOB-131)."""
        ready = tmp_path / "ready"
        ready.mkdir()
        StatisticRegistry(ready).add(define_statistic(_count(), label="Theirs"))
        steps = 0
        for steps in itertools.count(1):
            folder = tmp_path / str(steps)
            library = folder / "library"
            library.mkdir(parents=True)
            registry = StatisticRegistry(library)
            if not empty:
                registry.add(define_statistic(_count().model_copy(update={"element": "mask"}), label="Masks"))
            shutil.copytree(ready, folder / "other")

            def replace(folder: Path = folder) -> None:
                (folder / "library").rename(folder / "moved")
                (folder / "other").rename(folder / "library")

            if not run_until(module, steps, replace, registry.add, BOXES):
                break
            labels = _store(library).to_arrow().column("label").to_pylist()
            assert labels == ["Theirs"], f"when it is replaced before line {steps}"
        assert steps > 5

    @pytest.mark.parametrize("first", [True, False], ids=["the first one", "another one"])
    @pytest.mark.parametrize("moved", [True, False], ids=["moved", "deleted"])
    @pytest.mark.parametrize("replaced", [True, False], ids=["replaced", "missing"])
    def test_one_that_goes_once_the_table_is_open_keeps_the_statistic_or_refuses_it(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, first: bool, moved: bool, replaced: bool
    ) -> None:
        """LanceDB makes every folder that it misses when it writes, and the statistic would be lost (ARCH-63)."""
        library = tmp_path / "library"
        library.mkdir()
        registry = StatisticRegistry(library)
        if not first:
            registry.add(define_statistic(_count(), label="Boxes"))
        statistic = define_statistic(_count().model_copy(update={"element": "mask"}), label="Masks")
        add = LanceTable.add

        def lost(table: LanceTable, *args: object, **options: object) -> object:
            library.rename(tmp_path / "moved")
            if not moved:
                shutil.rmtree(tmp_path / "moved")
            if replaced:
                library.mkdir()
            return add(table, *args, **options)

        with monkeypatch.context() as patched:
            patched.setattr(LanceTable, "add", lost)
            if moved:
                assert registry.add(statistic) == (statistic, True)
            else:
                with pytest.raises(Exception if replaced else LibraryMissingError):
                    registry.add(statistic)

        assert library.exists() == replaced
        assert not replaced or list(library.iterdir()) == []
        if moved:
            assert statistic.name in _store(tmp_path / "moved").to_arrow().column("name").to_pylist()

    def test_a_library_restored_from_a_copy_is_the_one_that_is_read(self, tmp_path: Path) -> None:
        library = tmp_path / "library"
        library.mkdir()
        registry = StatisticRegistry(library)
        registry.add(define_statistic(_count(), label="Boxes"))
        shutil.copytree(library, tmp_path / "copy")
        shutil.rmtree(library)
        assert registry.definitions() == []
        (tmp_path / "copy").rename(library)

        assert [found.label for found in registry.definitions()] == ["Boxes"]
        assert registry.add(define_statistic(_count().model_copy(update={"element": "mask"}), label="Masks"))[1]
        assert _store(library).count_rows() == 2

    def test_a_statistic_added_is_kept_for_the_library(self, tmp_path: Path) -> None:
        definition = define_statistic(_count(), label="Boxes")

        stored, added = StatisticRegistry(tmp_path).add(definition)

        assert added
        assert stored == definition
        assert StatisticRegistry(tmp_path).definitions() == [definition]
        assert StatisticRegistry(tmp_path).get(StatisticLevel.RECORD, "bbox_count") == definition

    def test_the_store_is_no_dataset_of_the_library(self, tmp_path: Path) -> None:
        Dataset.create(tmp_path / "ds", DatasetInfo(id="ds", name="ds", record=Record))
        StatisticRegistry(tmp_path).add(define_statistic(_count()))

        assert [info.id for info in DatasetInfo.load_directory(tmp_path)] == ["ds"]

    def test_composing_it_again_gives_the_one_there(self, tmp_path: Path) -> None:
        first, _ = StatisticRegistry(tmp_path).add(define_statistic(_count(), label="Boxes"))

        again, added = StatisticRegistry(tmp_path).add(define_statistic(_count(), label="Other label"))

        assert not added
        assert again == first
        assert len(StatisticRegistry(tmp_path).definitions()) == 1

    def test_a_level_is_a_statistic_of_its_own(self, tmp_path: Path) -> None:
        registry = StatisticRegistry(tmp_path)
        registry.add(define_statistic(_count(StatisticLevel.ENTITY), label="Boxes per object"))
        registry.add(define_statistic(_count(), label="Boxes per record"))

        assert [(definition.level, definition.label) for definition in registry.definitions()] == [
            (StatisticLevel.RECORD, "Boxes per record"),
            (StatisticLevel.ENTITY, "Boxes per object"),
        ]

    def test_a_name_held_by_other_choices_gets_a_column_of_its_own(self, tmp_path: Path) -> None:
        """Two values that differ by case alone make the same name: neither is refused."""
        registry = StatisticRegistry(tmp_path)
        upper, _ = registry.add(define_statistic(_count(attribute=AttributeFilter(field="category", value="Car"))))

        lower, added = registry.add(define_statistic(_count(attribute=AttributeFilter(field="category", value="car"))))

        assert added
        assert upper.name == "bbox_count_category_car"
        assert lower.name.startswith("bbox_count_category_car_")
        assert registry.get(StatisticLevel.RECORD, lower.name) == lower

    def test_a_value_typed_to_make_the_name_ended_with_a_hash_does_not_take_it(self, tmp_path: Path) -> None:
        registry = StatisticRegistry(tmp_path)
        lower = _count(attribute=AttributeFilter(field="category", value="car"))
        digest = hashlib.sha256(lower.model_dump_json().encode("utf-8")).hexdigest()[:8]
        registry.add(define_statistic(_count(attribute=AttributeFilter(field="category", value="Car"))))
        typed_value = AttributeFilter(field="category", value=f"car {digest}")
        typed, _ = registry.add(define_statistic(_count(attribute=typed_value)))

        third, added = registry.add(define_statistic(lower))

        assert added
        assert typed.name == f"bbox_count_category_car_{digest}"
        assert third.name == f"bbox_count_category_car_{digest}_2"

    def test_a_name_held_by_a_row_that_no_longer_reads_is_taken(self, tmp_path: Path) -> None:
        registry = StatisticRegistry(tmp_path)
        registry.add(define_statistic(_count(StatisticLevel.ENTITY)))
        broken = _row_of(define_statistic(_count())) | {"choices": '{"level": "nowhere"}'}
        _store(tmp_path).add(pa.Table.from_pylist([broken], schema=_SCHEMA))

        added, _ = registry.add(define_statistic(_count()))

        assert added.name.startswith("bbox_count_") and added.name != "bbox_count"

    def test_a_row_that_no_longer_reads_is_logged_once(self, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
        registry = StatisticRegistry(tmp_path)
        registry.add(define_statistic(_count()))
        broken = _row_of(define_statistic(_count(StatisticLevel.ENTITY))) | {"choices": '{"level": "nowhere"}'}
        _store(tmp_path).add(pa.Table.from_pylist([broken], schema=_SCHEMA))

        with caplog.at_level(logging.WARNING, logger="pixano.statistics.registry"):
            registry.definitions()
            registry.definitions()

        assert len([record for record in caplog.records if "cannot be read" in record.getMessage()]) == 1

    def test_a_statistic_composed_at_once_by_two_requests_is_kept_once(self, tmp_path: Path) -> None:
        registry = StatisticRegistry(tmp_path)
        start = threading.Barrier(2)

        def compose() -> None:
            start.wait()
            registry.add(define_statistic(_count()))

        threads = [threading.Thread(target=compose) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert _store(tmp_path).count_rows() == 1

    def test_a_row_stored_twice_is_read_once(self, tmp_path: Path) -> None:
        registry = StatisticRegistry(tmp_path)
        first, _ = registry.add(define_statistic(_count()))
        _store(tmp_path).add(pa.Table.from_pylist([_row_of(define_statistic(_count()))], schema=_SCHEMA))

        assert registry.definitions() == [first]

    def test_a_row_that_no_longer_reads_as_a_statistic_is_left_out(self, tmp_path: Path) -> None:
        registry = StatisticRegistry(tmp_path)
        kept, _ = registry.add(define_statistic(_count()))
        broken = _row_of(define_statistic(_count(StatisticLevel.ENTITY))) | {"choices": '{"level": "nowhere"}'}
        _store(tmp_path).add(pa.Table.from_pylist([broken], schema=_SCHEMA))

        assert registry.definitions() == [kept]

    def test_a_measure_that_changed_composes_a_statistic_of_its_own(self, tmp_path, monkeypatch) -> None:
        registry = StatisticRegistry(tmp_path)
        before, _ = registry.add(define_statistic(_count()))
        monkeypatch.setitem(definitions_module.MEASURE_VERSIONS, StatisticMeasure.COUNT, 2)

        after, added = registry.add(define_statistic(_count()))

        assert added
        assert (before.name, after.name) == ("bbox_count", "bbox_count_v2")
        assert [definition.is_current for definition in registry.definitions()] == [False, True]

    def test_an_area_keeps_its_choices(self, tmp_path: Path) -> None:
        registry = StatisticRegistry(tmp_path)
        choices = StatisticChoices(
            level=StatisticLevel.RECORD,
            element="mask",
            measure=StatisticMeasure.AREA,
            aggregation=StatisticAggregation.MAX,
        )
        registry.add(define_statistic(choices))

        assert registry.definitions()[0].choices == choices
