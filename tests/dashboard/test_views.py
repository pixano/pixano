# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The views of a dataset's dashboard: named sets of the overview's cards, kept in the library."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from pixano.dashboard import views as views_module
from pixano.dashboard.views import (
    DashboardViews,
    ViewCard,
    ViewConflict,
    ViewContent,
    ViewNotFound,
    ViewRefused,
)


DATASET = "dataset-1"


def _content(name: str = "Sizes", *card_ids: str) -> ViewContent:
    return ViewContent(name=name, cards=[ViewCard(card_id=card_id) for card_id in card_ids or ("field:split",)])


class TestViewContent:
    def test_a_name_is_kept_without_its_spaces(self):
        assert _content("  Sizes  ").name == "Sizes"

    def test_a_blank_name_is_refused(self):
        with pytest.raises(ValidationError):
            _content("   ")

    def test_a_card_shown_twice_is_refused(self):
        with pytest.raises(ValidationError, match="each card once"):
            _content("Sizes", "statistic:bbox_count", "statistic:bbox_count")

    def test_a_card_draws_its_splits_only_when_asked(self):
        assert ViewCard(card_id="field:split").by_split is False


class TestDashboardViews:
    def test_a_library_without_views_lists_none(self, tmp_path: Path):
        assert DashboardViews(tmp_path).views_of(DATASET) == []

    def test_a_view_created_is_listed_after_a_new_opening(self, tmp_path: Path):
        created = DashboardViews(tmp_path).create(DATASET, _content("Sizes", "image:images:width"))

        listed = DashboardViews(tmp_path).views_of(DATASET)

        assert [view.id for view in listed] == [created.id]
        assert listed[0].version == 1
        assert [card.card_id for card in listed[0].cards] == ["image:images:width"]

    def test_views_are_kept_per_dataset(self, tmp_path: Path):
        store = DashboardViews(tmp_path)
        store.create(DATASET, _content("Sizes"))

        assert store.views_of("dataset-2") == []

    def test_a_name_taken_in_the_dataset_is_refused_whatever_its_case(self, tmp_path: Path):
        store = DashboardViews(tmp_path)
        store.create(DATASET, _content("Sizes"))

        with pytest.raises(ViewRefused):
            store.create(DATASET, _content("sizes"))

    def test_a_dataset_takes_at_most_its_number_of_views(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(views_module, "MAX_VIEWS_PER_DATASET", 1)
        store = DashboardViews(tmp_path)
        store.create(DATASET, _content("Sizes"))

        with pytest.raises(ViewRefused, match="at most 1"):
            store.create(DATASET, _content("Review"))

    def test_a_replacement_from_the_version_read_raises_the_version(self, tmp_path: Path):
        store = DashboardViews(tmp_path)
        created = store.create(DATASET, _content("Sizes"))

        replaced = store.replace(DATASET, created.id, _content("Sizes", "statistic:bbox_count"), created.version)

        assert replaced.version == created.version + 1
        assert [card.card_id for card in store.views_of(DATASET)[0].cards] == ["statistic:bbox_count"]

    def test_a_replacement_from_an_older_version_is_refused(self, tmp_path: Path):
        store = DashboardViews(tmp_path)
        created = store.create(DATASET, _content("Sizes"))
        store.replace(DATASET, created.id, _content("Sizes"), created.version)

        with pytest.raises(ViewConflict):
            store.replace(DATASET, created.id, _content("Sizes"), created.version)

    def test_a_view_may_keep_its_own_name_when_replaced(self, tmp_path: Path):
        store = DashboardViews(tmp_path)
        created = store.create(DATASET, _content("Sizes"))

        assert store.replace(DATASET, created.id, _content("Sizes"), created.version).name == "Sizes"

    def test_a_deleted_view_is_listed_no_more(self, tmp_path: Path):
        store = DashboardViews(tmp_path)
        created = store.create(DATASET, _content("Sizes"))

        store.delete(DATASET, created.id)

        assert store.views_of(DATASET) == []

    def test_an_unknown_view_is_not_found(self, tmp_path: Path):
        store = DashboardViews(tmp_path)

        with pytest.raises(ViewNotFound):
            store.delete(DATASET, "missing")
        with pytest.raises(ViewNotFound):
            store.replace(DATASET, "missing", _content(), 1)
