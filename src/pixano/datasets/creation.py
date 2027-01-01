# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Making an empty dataset, which a person fills afterwards (API-96, DATA-67)."""

from __future__ import annotations

import shutil
from collections.abc import Iterable
from datetime import datetime, timezone
from typing import TYPE_CHECKING

import shortuuid

from .dataset import Dataset
from .dataset_info import DatasetInfo
from .entity_attributes import EntityAttribute, with_attributes
from .io.spec import workspace_preset
from .utils.errors import NameTakenError
from .workspaces import WorkspaceType


if TYPE_CHECKING:
    from pixano.db import Catalogue


def create_dataset_of_images(
    catalogue: Catalogue, name: str, description: str = "", attributes: Iterable[EntityAttribute] = ()
) -> str:
    """Put a dataset of images that holds no record in the library.

    It has one view, `image`, and takes every kind of annotation (DATA-54). It is made in the folder where it stays,
    named after its ID. Until the catalogue names that folder, it is no dataset (DATA-32).

    Args:
        catalogue: The catalogue of the library, which is a local folder.
        name: Its name, exact.
        description: The text that says what it is.
        attributes: What its objects say of themselves.

    Returns:
        Its ID.

    Raises:
        NameTakenError: A dataset has this name, one made meanwhile included. Nothing was made.
        AttributeNameTakenError: An attribute cannot have its name. Nothing was made.
    """
    preset = workspace_preset(WorkspaceType.IMAGE)
    assert preset.entity is not None
    entity = with_attributes(preset.entity, attributes)
    # The catalogue refuses the name of another in its transaction: asked first, no folder is made for nothing.
    if catalogue.find_by_name(name) is not None:
        raise NameTakenError(name)
    info = DatasetInfo(
        id=shortuuid.uuid(),
        name=name,
        description=description,
        creation_date=datetime.now(timezone.utc).isoformat(),
        workspace=preset.workspace,
        record=preset.record,
        entity=entity,
        views=preset.views,
    )
    folder = catalogue.library_dir / info.id
    try:
        dataset = Dataset.create(folder, info)
        with catalogue.adding(dataset, folder.name):
            pass  # its folder is there already
    except BaseException:
        # Asked rather than supposed: a commit whose answer was lost may have been made.
        if catalogue.find(info.id) is None:
            shutil.rmtree(folder, ignore_errors=True)
            raise
    return info.id
