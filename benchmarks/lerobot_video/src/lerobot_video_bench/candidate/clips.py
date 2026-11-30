# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Cut one episode's clip out of a shared shard, without re-encoding, and its poster.

A stream copy can only start on a keyframe. Asked to start on frame ``s`` that is not one,
``ffmpeg -ss s -c copy`` starts on the keyframe before it and either shows that extra frame (no
edit list) or hides it behind an edit list, which a player may or may not honour. Measured on the
lab's sample: the first frame shown was 612 for a window starting at 613.

Two ways to cut, both kept so that a browser's behaviour can be compared:

- ``keyframe-window`` (default): cut from ``k0``, the last keyframe at or before ``s``, without an
  edit list, and keep the offset ``s - k0`` in the row (``from_timestamp = (s - k0) / fps``). The
  file is plain; the window says where the episode starts in it;
- ``editlist``: cut from ``s`` and let the muxer write an edit list that skips the pre-roll.

The clip keeps the shard's codec, profile and timescale, and gets ``faststart`` (the index before
the samples) so that the first byte range a player asks for holds the whole index.
"""

import json
import subprocess
import tempfile
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Any

from ..corpus.mp4 import layout


STRATEGIES = ("keyframe-window", "editlist")


@dataclass
class ShardInfo:
    """What a cut needs to know about a shard: keyframes, frame rate, timescale."""

    keyframes: list[int]
    fps: Fraction
    timescale: int
    codec: str
    profile: str
    width: int
    height: int


@dataclass
class Clip:
    """One episode's clip for one camera."""

    start: int
    end: int
    k0: int
    offset_frames: int
    data: bytes
    poster: bytes
    strategy: str
    layout: dict[str, Any] = field(default_factory=dict)


def shard_info(shard: Path) -> ShardInfo:
    """Probe a shard's packets (no decoding) for its keyframes, frame rate and timescale."""
    out = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=time_base,r_frame_rate,codec_name,profile,width,height:packet=pts,flags",
            "-of",
            "json",
            str(shard),
        ],
        check=True,
        capture_output=True,
    ).stdout
    payload = json.loads(out)
    stream = payload["streams"][0]
    time_base = Fraction(stream["time_base"])
    fps = Fraction(stream["r_frame_rate"])
    keyframes = sorted(
        round(int(packet["pts"]) * time_base * fps)
        for packet in payload.get("packets", [])
        if "K" in packet.get("flags", "") and packet.get("pts") not in (None, "N/A")
    )
    return ShardInfo(
        keyframes=keyframes,
        fps=fps,
        timescale=time_base.denominator,
        codec=stream.get("codec_name", ""),
        profile=stream.get("profile", ""),
        width=int(stream.get("width", 0)),
        height=int(stream.get("height", 0)),
    )


def _seconds(frame: float, fps: Fraction) -> str:
    return f"{max(0.0, float(frame / fps)):.6f}"


def cut(shard: Path, start: int, end: int, info: ShardInfo, strategy: str = "keyframe-window") -> Clip:
    """Stream-copy frames ``[start, end)`` of a shard into an MP4 clip held in memory."""
    if strategy not in STRATEGIES:
        raise ValueError(f"unknown strategy {strategy!r}")
    k0 = max(k for k in info.keyframes if k <= start)
    if strategy == "keyframe-window":
        # A target a quarter frame after k0 lands on k0 whatever the rounding of the timestamp.
        args = ["-ss", _seconds(k0 + 0.25, info.fps), "-i", str(shard), "-frames:v", str(end - k0)]
        args += ["-use_editlist", "0"]
        offset = start - k0
    else:
        # The pre-roll packet counts in -frames:v even though the edit list hides it.
        args = ["-ss", _seconds(start, info.fps), "-i", str(shard), "-frames:v", str(end - k0)]
        offset = 0
    with tempfile.TemporaryDirectory(prefix="pixano-clip-") as folder:
        target = Path(folder) / "clip.mp4"
        command = ["ffmpeg", "-nostdin", "-v", "error", "-y", *args, "-map", "0:v:0", "-c", "copy", "-an"]
        command += ["-map_metadata", "-1", "-video_track_timescale", str(info.timescale)]
        command += ["-movflags", "+faststart", str(target)]
        subprocess.run(command, check=True, capture_output=True)
        clip_layout = layout(target)
        data = target.read_bytes()
    if strategy == "keyframe-window" and (clip_layout["edit_list_skips"] or not clip_layout["faststart"]):
        raise RuntimeError(f"clip [{start}, {end}) of {shard.name} is not a plain faststart file: {clip_layout}")
    return Clip(start, end, k0, offset, data, b"", strategy, clip_layout)


def poster(shard: Path, frame: int, info: ShardInfo, width: int = 256) -> bytes:
    """Decode one frame of a shard and return it as a JPEG ``width`` pixels wide (DATA-24)."""
    # Accurate seek: the first frame whose time is at or after the target, a quarter frame early.
    command = ["ffmpeg", "-nostdin", "-v", "error", "-ss", _seconds(frame - 0.25, info.fps), "-i", str(shard)]
    command += ["-frames:v", "1", "-vf", f"scale={width}:-2", "-q:v", "3", "-f", "image2pipe", "-c:v", "mjpeg", "-"]
    return subprocess.run(command, check=True, capture_output=True).stdout
