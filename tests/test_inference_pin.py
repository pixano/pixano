# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The version range of `pixano-inference` that `pixano` declares (INF-1, INF-38).

In a checkout, uv installs it from `packages/pixano-inference` whatever its version. Installed from its
wheel, `pixano` takes it from PyPI in that range: outside of it, the two would not be the same client.
Neither uv nor the lock files check that range in a checkout, so these tests do. They read the metadata
of the installed `pixano`: after a change of `pyproject.toml`, run `uv sync` first.
"""

from importlib.metadata import requires

from packaging.requirements import Requirement
from pixano_inference.__version__ import __version__


# The first release of `pixano-inference` that reads value images as numbers (INF-38). Before it, 0.7.1,
# which Pixano required until then, makes an 8-bit image of a value image and refuses a `.npy`, and so
# would a patch of it, such as 0.7.2.
VALUE_IMAGES_RELEASE = "0.8.0"
EARLIER_VERSIONS = ("0.7.1", "0.7.2")


def _declared_ranges() -> list[Requirement]:
    declared = [r for r in map(Requirement, requires("pixano")) if r.name == "pixano-inference"]
    assert declared, "pixano declares no dependency on pixano-inference"
    return declared


def test_the_declared_range_admits_the_pixano_inference_of_this_repository():
    for requirement in _declared_ranges():
        assert requirement.specifier.contains(__version__, prereleases=True), f"{requirement} excludes {__version__}"


def test_the_declared_range_requires_the_release_that_reads_value_images():
    for requirement in _declared_ranges():
        assert VALUE_IMAGES_RELEASE in requirement.specifier, f"{requirement} excludes {VALUE_IMAGES_RELEASE}"
        for version in EARLIER_VERSIONS:
            assert version not in requirement.specifier, f"{requirement} admits {version}, which reads no value images"
