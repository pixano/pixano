# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The views of a dataset's dashboard: named sets of the overview's cards, shared by everyone the library serves.

A view names the cards it shows by their overview id (`field:split`, `statistic:bbox_count`…), so that
it shows anything the overview measures: the records' fields, their images, their objects and every
statistic the dataset computed.

They are kept in one JSON file of the library's store folder, keyed by dataset. One process writes it,
the application's: a lock serialises its requests, and each write replaces the file whole, so that a
reader never meets half a file.
"""

import json
import os
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

from pydantic import BaseModel, Field, field_validator, model_validator

from pixano.statistics.registry import LIBRARY_STORE_DIR


#: The file of the library's store folder that holds the views of every dataset.
VIEWS_FILE = "dashboard_views.json"
MAX_VIEW_NAME_LENGTH = 80
#: The most cards a view shows: a page of them is what a person reads.
MAX_CARDS_PER_VIEW = 24
#: The longest card id kept: an overview id is a prefix, a table and a column name.
MAX_CARD_ID_LENGTH = 256
MAX_VIEWS_PER_DATASET = 50


class ViewCard(BaseModel):
    """A card of a view: a card of the overview, and how it is drawn.

    Attributes:
        card_id: The overview's id of the card.
        by_split: Whether its bars show each split of their records.
    """

    card_id: str = Field(min_length=1, max_length=MAX_CARD_ID_LENGTH)
    by_split: bool = False


class ViewContent(BaseModel):
    """What a person sets of a view: its name and its cards, in their order."""

    name: str = Field(min_length=1, max_length=MAX_VIEW_NAME_LENGTH)
    cards: list[ViewCard] = Field(default_factory=list, max_length=MAX_CARDS_PER_VIEW)

    @field_validator("name")
    @classmethod
    def _named(cls, name: str) -> str:
        if not name.strip():
            raise ValueError("A view needs a name.")
        return name.strip()

    @model_validator(mode="after")
    def _each_card_once(self) -> "ViewContent":
        keys = [card.card_id for card in self.cards]
        if len(set(keys)) != len(keys):
            raise ValueError("A view shows each card once.")
        return self


class DashboardView(ViewContent):
    """A view as the library keeps it.

    Attributes:
        id: Its identifier.
        version: How many times it was written: a change made from an older version is refused.
        updated_at: When it was last written.
    """

    id: str
    version: int
    updated_at: datetime


class ViewNotFound(KeyError):
    """The dataset has no such view."""


class ViewConflict(Exception):
    """The view changed since the version the change was made from."""


class ViewRefused(ValueError):
    """The change would give the dataset two views of one name, or too many views."""


class DashboardViews:
    """The dashboard views of every dataset of a library."""

    def __init__(self, library_dir: Path) -> None:
        """Open the views of a library, whose file comes with the first view written.

        Args:
            library_dir: The library's folder.
        """
        self._file = Path(library_dir) / LIBRARY_STORE_DIR / VIEWS_FILE
        self._lock = threading.Lock()

    def views_of(self, dataset_id: str) -> list[DashboardView]:
        """The views of a dataset, in the order they were made."""
        with self._lock:
            return self._load().get(dataset_id, [])

    def create(self, dataset_id: str, content: ViewContent) -> DashboardView:
        """Add a view to a dataset.

        Raises:
            ViewRefused: The dataset has a view of that name, or as many views as it may.
        """
        with self._lock:
            views = self._load()
            own = views.setdefault(dataset_id, [])
            if len(own) >= MAX_VIEWS_PER_DATASET:
                raise ViewRefused(f"A dataset has at most {MAX_VIEWS_PER_DATASET} views.")
            self._refuse_taken_name(own, content.name, None)
            view = DashboardView(
                id=uuid.uuid4().hex,
                version=1,
                updated_at=datetime.now(timezone.utc),
                **content.model_dump(),
            )
            own.append(view)
            self._save(views)
            return view

    def replace(self, dataset_id: str, view_id: str, content: ViewContent, version: int) -> DashboardView:
        """Replace a view's name and cards, from the version the change was made from.

        Raises:
            ViewNotFound: The dataset has no such view.
            ViewConflict: The view changed since that version.
            ViewRefused: Another view of the dataset has that name.
        """
        with self._lock:
            views = self._load()
            own = views.get(dataset_id, [])
            position = self._position(own, view_id)
            if own[position].version != version:
                raise ViewConflict("The view changed meanwhile: read it again, then change it.")
            self._refuse_taken_name(own, content.name, view_id)
            own[position] = DashboardView(
                id=view_id,
                version=version + 1,
                updated_at=datetime.now(timezone.utc),
                **content.model_dump(),
            )
            self._save(views)
            return own[position]

    def delete(self, dataset_id: str, view_id: str) -> None:
        """Delete a view.

        Raises:
            ViewNotFound: The dataset has no such view.
        """
        with self._lock:
            views = self._load()
            own = views.get(dataset_id, [])
            del own[self._position(own, view_id)]
            self._save(views)

    @staticmethod
    def _position(views: list[DashboardView], view_id: str) -> int:
        for position, view in enumerate(views):
            if view.id == view_id:
                return position
        raise ViewNotFound(view_id)

    @staticmethod
    def _refuse_taken_name(views: list[DashboardView], name: str, view_id: str | None) -> None:
        if any(view.name.casefold() == name.casefold() and view.id != view_id for view in views):
            raise ViewRefused(f"The dataset has a view named “{name}” already.")

    def _load(self) -> dict[str, list[DashboardView]]:
        if not self._file.is_file():
            return {}
        stored = json.loads(self._file.read_text(encoding="utf-8"))
        return {
            dataset_id: [DashboardView.model_validate(view) for view in views] for dataset_id, views in stored.items()
        }

    def _save(self, views: dict[str, list[DashboardView]]) -> None:
        self._file.parent.mkdir(parents=True, exist_ok=True)
        written = self._file.with_suffix(".tmp")
        payload = {
            dataset_id: [view.model_dump(mode="json") for view in own] for dataset_id, own in views.items() if own
        }
        written.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(written, self._file)
