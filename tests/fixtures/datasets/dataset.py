# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================


import atexit
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import pytest
import shortuuid

from pixano.datasets.dataset import Dataset, DatasetInfo
from pixano.datasets.io.testing import add_to_library
from pixano.datasets.workspaces import WorkspaceType
from pixano.features import BBox, Entity, Image, Message, Record
from pixano.schemas.annotations.compressed_rle import CompressedRLE
from pixano.schemas.annotations.keypoints import KeyPoints
from pixano.schemas.annotations.tracklet import Tracklet
from tests.fixtures.datasets.builders.builder import (
    DatasetBuilderImageBboxesKeypoint,
    DatasetBuilderMultiViewTrackingAndImage,
    DatasetBuilderVQA,
)
from tests.fixtures.datasets.dataset_info import RecordWithCategories, RecordWithMetadata


# One for each session: two that run at once share nothing.
LIBRARY_DIR = Path(tempfile.mkdtemp(prefix="pixano-tests-")) / "library"
atexit.register(shutil.rmtree, LIBRARY_DIR.parent, ignore_errors=True)


@pytest.fixture(scope="session")
def dataset_image_bboxes_keypoint() -> Dataset:
    info = DatasetInfo(
        id="dataset_image_bboxes_keypoint",
        name="dataset_image_bboxes_keypoint",
        description="Description dataset_image_bboxes_keypoint.",
        workspace=WorkspaceType.IMAGE,
        record=RecordWithMetadata,
        entity=Entity,
        bbox=BBox,
        views={"image": Image},
    )
    builder = DatasetBuilderImageBboxesKeypoint(
        info=info,
        target_dir=LIBRARY_DIR / "dataset_image_bboxes_keypoint",
    )
    return add_to_library(builder.build(mode="overwrite", check_integrity="none"))


@pytest.fixture(scope="session")
def dataset_vqa() -> Dataset:
    info = DatasetInfo(
        id="dataset_vqa",
        name="dataset_vqa",
        description="Description dataset_vqa.",
        workspace=WorkspaceType.IMAGE_VQA,
        record=Record,
        message=Message,
        views={"image": Image},
    )
    builder = DatasetBuilderVQA(
        info=info,
        target_dir=LIBRARY_DIR / "dataset_vqa",
    )
    return add_to_library(builder.build(mode="overwrite", check_integrity="none"))


@pytest.fixture(scope="session")
def dataset_multi_view_tracking_and_image(
    sequence_frame_category,
    entity_category,
    bbox_difficult,
    view_embedding_8,
) -> Dataset:
    info = DatasetInfo(
        id="dataset_multi_view_tracking_and_image",
        name="dataset_multi_view_tracking_and_image",
        description="Description dataset_multi_view_tracking_and_image.",
        workspace=WorkspaceType.VIDEO,
        record=RecordWithCategories,
        entity=entity_category,
        bbox=bbox_difficult,
        mask=CompressedRLE,
        keypoint=KeyPoints,
        tracklet=Tracklet,
        views={
            "video": sequence_frame_category,
            "image": Image,
        },
    )
    builder = DatasetBuilderMultiViewTrackingAndImage(
        info=info,
        target_dir=LIBRARY_DIR / "dataset_multi_view_tracking_and_image",
    )
    return add_to_library(builder.build(mode="overwrite", check_integrity="none"))


def copy_dataset(dataset: Dataset, library_dir: Path | None = None, new_id: str = "") -> Dataset:
    """A dataset with the same rows, under an ID of its own, in another library.

    Args:
        dataset: The dataset to copy.
        library_dir: The library. None: a new one.
        new_id: The ID of the copy, and its folder.
    """
    library_dir = library_dir or Path(tempfile.mkdtemp()) / "library"
    now = datetime.now(timezone.utc).isoformat()
    info = dataset.info.model_copy(update={"id": new_id or shortuuid.uuid(), "creation_date": now})
    copy = Dataset.create(library_dir / info.id, info)
    for name in dataset.info.tables:
        if (rows := dataset.open_table(name).to_arrow()).num_rows:
            copy.open_table(name).add(rows)
    return add_to_library(copy)


@pytest.fixture(scope="function")
def dataset_image_bboxes_keypoint_copy(dataset_image_bboxes_keypoint: Dataset) -> Dataset:
    return copy_dataset(dataset_image_bboxes_keypoint)


@pytest.fixture(scope="function")
def dataset_multi_view_tracking_and_image_copy(dataset_multi_view_tracking_and_image: Dataset) -> Dataset:
    return copy_dataset(dataset_multi_view_tracking_and_image)


@pytest.fixture(scope="function")
def dataset_vqa_copy(dataset_vqa: Dataset) -> Dataset:
    return copy_dataset(dataset_vqa)
