# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

import shutil
import subprocess

import pytest


def _has_libx264() -> bool:
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        return False
    encoders = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True).stdout
    return "libx264" in encoders


needs_ffmpeg = pytest.mark.skipif(not _has_libx264(), reason="needs ffmpeg and ffprobe with libx264")

#: A small probe: 60 frames, three episodes, the second starting on an odd frame.
PROBE_FRAMES = 60
PROBE_BOUNDARIES = [0, 20, 41, 60]


@pytest.fixture(autouse=True)
def bench_home(tmp_path_factory, monkeypatch):
    """Keep caches and datasets of the tests out of the real working folder."""
    home = tmp_path_factory.getbasetemp() / "bench-home"
    monkeypatch.setenv("PIXANO_BENCH_HOME", str(home))
    return home


@pytest.fixture(scope="session")
def probe_corpus(tmp_path_factory):
    """Build a barcoded probe corpus once for the session."""
    if not _has_libx264():
        pytest.skip("needs ffmpeg and ffprobe with libx264")
    import os

    root = tmp_path_factory.mktemp("corpora")
    previous = os.environ.get("PIXANO_BENCH_HOME")
    os.environ["PIXANO_BENCH_HOME"] = str(tmp_path_factory.getbasetemp() / "bench-home")
    try:
        from lerobot_video_bench.corpus.probe import make_probe_corpus

        out, manifest = make_probe_corpus(
            root, frames=PROBE_FRAMES, boundaries=PROBE_BOUNDARIES, width=320, height=240
        )
    finally:
        if previous is None:
            os.environ.pop("PIXANO_BENCH_HOME", None)
        else:
            os.environ["PIXANO_BENCH_HOME"] = previous
    return out, manifest
