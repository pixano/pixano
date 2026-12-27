# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The library: its datasets, and the images that they hold."""

from pytest_bdd import given, then

from tests.acceptance.helpers import (
    ids_of_datasets_named,
    images_of_datasets_named,
    images_of_folders,
    list_datasets,
    sentence,
)


@given("my Pixano library is empty")
def my_library_is_empty(api):
    """Starts Pixano on a new data directory, whose library holds no dataset."""


@then(sentence('my library holds exactly one dataset, named "{dataset:Text}"'))
def my_library_holds_one_dataset(api, dataset):
    """Checks the names of all the datasets that the REST API lists."""
    assert [listed["name"] for listed in list_datasets(api)] == [dataset]


@then(sentence('"{dataset:Text}" has the same ID as before'))
def the_dataset_has_the_same_id(api, earlier_ids, dataset):
    """Checks that one dataset has that name, and the ID that it had when the `Given` steps had filled it."""
    assert ids_of_datasets_named(api, dataset) == [earlier_ids[dataset]]


@then(sentence('"{dataset:Text}" holds each image of "{folder:Text}" exactly once, and no other image'))
def the_dataset_holds_the_images_of_the_folder(api, folders, dataset, folder):
    """Checks that one dataset has that name, and that the REST API serves the files of the folder as its images."""
    assert images_of_datasets_named(api, dataset) == [images_of_folders(folders / folder)]


@then(sentence('"{dataset:Text}" holds each image of "{one:Text}" and "{two:Text}" exactly once, and no other image'))
def the_dataset_holds_the_images_of_both_folders(api, folders, dataset, one, two):
    """Checks that one dataset has that name, and that the REST API serves the files of both folders as its images."""
    assert images_of_datasets_named(api, dataset) == [images_of_folders(folders / one, folders / two)]
