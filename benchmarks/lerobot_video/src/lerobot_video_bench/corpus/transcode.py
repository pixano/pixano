# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Re-encode a one-episode recording with another codec, to derive a corpus from it.

The question: does the answer about scrubbing hold for the codec LeRobot writes by default? The
lab's sample is H.264; LeRobot v3 encodes AV1 (``libsvtav1``, one keyframe every 2 frames, CRF
30, ``yuv420p``). The copy keeps everything but the video: the same frames (decoded and encoded
again, so with a second generation of loss), the same count, the same frame rate and time base.
``derive`` then cuts it like the original; the recorder's manifests are left out, since they
describe the original bytes.
"""

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .media import probe_stream


TRANSCODE_NAME = "bench_transcode.json"

#: LeRobot v3's defaults (``encode_video_frames``); the preset is the harness's choice.
DEFAULTS: dict[str, dict[str, Any]] = {
    "av1": {"encoder": "libsvtav1", "gop": 2, "crf": 30, "preset": 8, "pix_fmt": "yuv420p"},
    "h264": {"encoder": "libx264", "gop": 2, "crf": 18, "preset": None, "pix_fmt": "yuv420p"},
}


def encoder_args(codec: str, *, gop: int, crf: int, preset: int | None) -> list[str]:
    """Return the ffmpeg output options for ``codec``: fixed GOP, no B-frames, constant quality."""
    if codec == "h264":
        args = ["-c:v", "libx264", "-profile:v", "baseline", "-g", str(gop), "-keyint_min", str(gop)]
        return args + ["-sc_threshold", "0", "-bf", "0", "-crf", str(crf)]
    if codec == "av1":
        args = ["-c:v", "libsvtav1", "-g", str(gop), "-crf", str(crf)]
        return args + (["-preset", str(preset)] if preset is not None else [])
    raise ValueError(f"unknown codec {codec!r}")


def _frames(path: Path) -> int:
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_packets"]
        + ["-show_entries", "stream=nb_read_packets", "-of", "csv=p=0", str(path)],
        capture_output=True,
        text=True,
        check=True,
    )
    return int(result.stdout.strip())


def transcode_shard(source: Path, target: Path, codec: str, params: dict[str, Any]) -> None:
    """Re-encode one shard, keeping its frames, time base and frame rate; ``+faststart``."""
    stream = probe_stream(source)
    timescale = str(stream.get("time_base", "1/15360")).split("/")[-1]
    target.parent.mkdir(parents=True, exist_ok=True)
    command = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(source), "-map", "0:v:0", "-an"]
    command += encoder_args(codec, gop=params["gop"], crf=params["crf"], preset=params["preset"])
    command += ["-pix_fmt", params["pix_fmt"], "-fps_mode", "passthrough"]
    command += ["-video_track_timescale", timescale, "-movflags", "+faststart", str(target)]
    subprocess.run(command, check=True)
    before, after = _frames(source), _frames(target)
    if before != after:
        raise RuntimeError(f"{target}: {after} frames after re-encoding, {before} before")


def transcode(source: Path, out: Path, codec: str, *, overwrite: bool = False, **overrides: Any) -> dict[str, Any]:
    """Copy the recording at ``source`` to ``out`` with every video shard re-encoded in ``codec``."""
    params = {**DEFAULTS[codec], **{key: value for key, value in overrides.items() if value is not None}}
    if out.exists():
        if not overwrite:
            raise FileExistsError(f"{out} exists; pass overwrite to replace it.")
        shutil.rmtree(out)
    ignore = shutil.ignore_patterns("videos", "manifests", "tmp", "writer.lock", ".*")
    shutil.copytree(source, out, ignore=ignore)
    info_path = out / "meta" / "info.json"
    info = json.loads(info_path.read_text(encoding="utf-8"))
    shards = sorted((source / "videos").rglob("*.mp4"))
    for shard in shards:
        transcode_shard(shard, out / shard.relative_to(source), codec, params)
    for feature in info["features"].values():
        if feature.get("dtype") == "video" and isinstance(feature.get("info"), dict):
            feature["info"].update(
                {"video.codec": codec, "video.g": params["gop"], "video.crf": params["crf"]}
                | ({"video.preset": params["preset"]} if params["preset"] is not None else {})
            )
    info_path.write_text(json.dumps(info, indent=4) + "\n", encoding="utf-8")
    record = {"codec": codec, **params, "source": source.name, "shards": len(shards)}
    (out / TRANSCODE_NAME).write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return record
