# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""What the harness needs to know about a video shard, through ffprobe and ffmpeg.

The facts that cost a decode (packets, frame checksums, thumbnails) are cached per shard, keyed
by the shard's sha256: the replicas of a corpus are copies of one shard and share one entry.
"""

import json
import subprocess
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any

import numpy as np

from ..paths import cache_dir
from .manifest import sha256_file


@dataclass(frozen=True)
class Packet:
    """One video packet, in presentation order."""

    frame: int
    pts: int
    size: int
    key: bool


def _run(command: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(command, check=True, capture_output=True)


def probe_stream(path: Path) -> dict[str, Any]:
    """Return the first video stream's technical description, as ffprobe reports it."""
    out = _run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=codec_name,profile,level,pix_fmt,width,height,r_frame_rate,avg_frame_rate,time_base,"
            "nb_frames,duration,bit_rate,has_b_frames:format=duration,size,bit_rate",
            "-of",
            "json",
            str(path),
        ]
    ).stdout
    payload = json.loads(out)
    stream = payload["streams"][0]
    stream["format"] = payload.get("format", {})
    return stream


def _shard_cache(path: Path) -> Path:
    folder = cache_dir() / "shards" / sha256_file(path)[:24]
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def packets(path: Path) -> list[Packet]:
    """Return the video packets of a shard, with their frame index, size and keyframe flag."""
    cache = _shard_cache(path) / "packets.json"
    if cache.is_file():
        return [Packet(**item) for item in json.loads(cache.read_text())]
    stream = probe_stream(path)
    time_base = Fraction(stream["time_base"])
    fps = Fraction(stream["r_frame_rate"])
    out = _run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "packet=pts,size,flags",
            "-of",
            "csv=p=0",
            str(path),
        ]
    ).stdout.decode()
    result = []
    for line in out.splitlines():
        fields = line.strip().split(",")
        if len(fields) < 3 or fields[0] in ("", "N/A"):
            continue
        pts = int(fields[0])
        result.append(Packet(frame=round(pts * time_base * fps), pts=pts, size=int(fields[1]), key="K" in fields[2]))
    result.sort(key=lambda packet: packet.pts)
    cache.write_text(json.dumps([packet.__dict__ for packet in result]))
    return result


def keyframes(path: Path) -> list[int]:
    """Return the frame indices of the keyframes of a shard."""
    return [packet.frame for packet in packets(path) if packet.key]


def window_bytes(path: Path, start: int, end: int) -> int:
    """Return the compressed bytes of the frames ``[start, end)`` of a shard."""
    return sum(packet.size for packet in packets(path) if start <= packet.frame < end)


def framemd5(path: Path) -> list[str]:
    """Return the MD5 of every decoded frame, in order (exact identity of decoded pixels)."""
    cache = _shard_cache(path) / "framemd5.json"
    if cache.is_file():
        return json.loads(cache.read_text())
    result = framemd5_uncached(path)
    cache.write_text(json.dumps(result))
    return result


def framemd5_uncached(path: Path, extra: list[str] | None = None) -> list[str]:
    """Return the MD5 of every decoded frame of a file, without caching it."""
    out = _run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), *(extra or []), "-f", "framemd5", "-"])
    return [
        line.split(",")[-1].strip() for line in out.stdout.decode().splitlines() if line and not line.startswith("#")
    ]


def block_mean(gray: np.ndarray, height: int, width: int) -> np.ndarray:
    """Downscale a grayscale image by averaging blocks (area interpolation), as float32."""
    rows = np.linspace(0, gray.shape[0], height + 1).astype(int)
    cols = np.linspace(0, gray.shape[1], width + 1).astype(int)
    summed = np.add.reduceat(np.add.reduceat(gray.astype(np.float64), rows[:-1], axis=0), cols[:-1], axis=1)
    counts = np.outer(np.diff(rows), np.diff(cols))
    return (summed / counts).astype(np.float32)


def iter_gray_frames(path: Path, width: int, height: int, select: str | None = None):
    """Yield the decoded frames of a file as full-resolution grayscale arrays (the Y plane)."""
    command = ["ffmpeg", "-nostdin", "-v", "error", "-i", str(path)]
    if select:
        command += ["-vf", f"select='{select}'", "-fps_mode", "passthrough"]
    command += ["-f", "rawvideo", "-pix_fmt", "gray", "-"]
    frame_bytes = width * height
    with subprocess.Popen(command, stdout=subprocess.PIPE) as process:
        assert process.stdout is not None
        while True:
            chunk = process.stdout.read(frame_bytes)
            if len(chunk) < frame_bytes:
                break
            yield np.frombuffer(chunk, dtype=np.uint8).reshape(height, width)
        if process.wait() != 0:
            raise RuntimeError(f"ffmpeg failed to decode {path}")


THUMB_HEIGHT, THUMB_WIDTH = 48, 64


def thumbnails(path: Path) -> np.ndarray:
    """Return a 64x48 grayscale thumbnail of every frame of a shard, shape ``(frames, 48, 64)``."""
    cache = _shard_cache(path) / f"thumbs-{THUMB_WIDTH}x{THUMB_HEIGHT}.npy"
    if cache.is_file():
        return np.load(cache)
    stream = probe_stream(path)
    frames = [
        block_mean(frame, THUMB_HEIGHT, THUMB_WIDTH)
        for frame in iter_gray_frames(path, int(stream["width"]), int(stream["height"]))
    ]
    result = np.stack(frames)
    np.save(cache, result)
    return result


def decode_frames(path: Path, indices: list[int]) -> dict[int, np.ndarray]:
    """Decode some frames of a shard, by index, as full-resolution grayscale arrays."""
    wanted = sorted(set(indices))
    if not wanted:
        return {}
    stream = probe_stream(path)
    select = "+".join(f"eq(n\\,{index})" for index in wanted)
    frames = list(iter_gray_frames(path, int(stream["width"]), int(stream["height"]), select=select))
    return dict(zip(wanted, frames))
