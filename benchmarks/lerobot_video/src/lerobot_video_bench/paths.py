# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Where the benchmark keeps its working data.

Corpora, datasets, caches and runs are large and machine-specific: they live outside the
repository, by default in ``~/pixano-bench.noindex``. On macOS a folder whose name ends in
``.noindex`` is skipped by Spotlight, which would otherwise index every file an import writes
and add noise to the timings.
"""

import os
from pathlib import Path


def bench_home() -> Path:
    """Return the working folder: ``PIXANO_BENCH_HOME``, else ``~/pixano-bench.noindex``."""
    configured = os.environ.get("PIXANO_BENCH_HOME")
    return Path(configured).expanduser() if configured else Path.home() / "pixano-bench.noindex"


def cache_dir() -> Path:
    """Return the folder of the per-shard caches (packets, framemd5, thumbnails)."""
    return bench_home() / "cache"


def repo_root() -> Path:
    """Return the root of the Pixano checkout this harness belongs to."""
    return Path(__file__).resolve().parents[4]
