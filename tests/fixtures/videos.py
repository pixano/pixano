# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Videos that ffmpeg makes, and the rows that hold them."""

import subprocess
from functools import cache
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import pytest

from pixano.datasets.io import ffmpeg_available, ffprobe_available
from pixano.schemas import Video


needs_ffmpeg = pytest.mark.skipif(
    not (ffmpeg_available() and ffprobe_available()), reason="ffmpeg/ffprobe not installed"
)

FPS = 25
NUM_FRAMES = 50


@cache
def make_video(seed: int = 0, container: str = "mp4") -> bytes:
    """A video of 2 s, of about 1 MB since its images are noise: several blocks of an answer."""
    with TemporaryDirectory() as folder:
        path = Path(folder) / f"video.{container}"
        noise = f"nullsrc=size=160x120:rate={FPS}:duration=2,noise=alls=100:allf=t:all_seed={seed}"
        command = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", noise, "-c:v", "mpeg4", "-q:v", "4", str(path)]
        subprocess.run(command, check=True)
        return path.read_bytes()


@cache
def make_poster(video: bytes) -> bytes:
    """The first image of a video, as a small JPEG."""
    with TemporaryDirectory() as folder:
        path, poster = Path(folder) / "video.mp4", Path(folder) / "poster.jpg"
        path.write_bytes(video)
        command = ["ffmpeg", "-v", "error", "-i", str(path), "-frames:v", "1", "-vf", "scale=64:-1", str(poster)]
        subprocess.run(command, check=True)
        return poster.read_bytes()


def video_row(id: str, schema: type[Video] = Video, **fields: Any) -> Video:
    """The row of a video that `make_video` made, or of one that is described the same."""
    described = {
        "record_id": "r0",
        "logical_name": "front",
        "format": "mp4",
        "codec": "mpeg4",
        "width": 160,
        "height": 120,
        "fps": FPS,
        "num_frames": NUM_FRAMES,
        "duration": NUM_FRAMES / FPS,
        "keyframe_distance": 12,
    }
    return schema(id=id, **{**described, **fields})
