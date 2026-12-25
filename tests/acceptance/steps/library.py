# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The library: its datasets, and the images that they hold."""

from pytest_bdd import given, then

from tests.acceptance.helpers import images_of_dataset, images_of_folder, list_datasets, sentence


@given("my Pixano library is empty")
def my_library_is_empty(api):
    """Starts Pixano on a new data directory, whose library holds no dataset."""


@then(sentence('my library holds exactly one dataset, named "{dataset:Text}"'))
def my_library_holds_one_dataset(api, dataset):
    """Checks the names of all the datasets that the REST API lists."""
    assert [listed["name"] for listed in list_datasets(api)] == [dataset]


@then(sentence('"{dataset:Text}" holds each image of "{folder:Text}" exactly once, and no other image'))
def the_dataset_holds_the_images_of_the_folder(api, folders, dataset, folder):
    """Checks the images of the dataset, as the REST API serves them, against the files of the folder."""
    assert images_of_dataset(api, dataset) == images_of_folder(folders / folder)
