# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The `pixano-inference` of this repository stays in the version range that `pixano` declares (INF-1).

In a checkout, uv installs it from `packages/pixano-inference` whatever its version. Installed from its
wheel, `pixano` takes it from PyPI in that range: outside of it, the two would not be the same client.
"""

from importlib.metadata import requires

from packaging.requirements import Requirement
from pixano_inference.__version__ import __version__


def test_the_declared_range_admits_the_pixano_inference_of_this_repository():
    declared = [r for r in map(Requirement, requires("pixano")) if r.name == "pixano-inference"]

    assert declared
    for requirement in declared:
        assert requirement.specifier.contains(__version__, prereleases=True), f"{requirement} excludes {__version__}"
