# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""A synthetic LeRobot v3 recording whose frames say which frame they are.

The probe corpus has the layout of the lab's sample and the encoding of its recorder (H.264
baseline, GOP=2, no B-frame, faststart, 30 fps, timescale 15360), but every frame carries the
barcode of its index in the shard and of its camera (:mod:`..accuracy.barcode`). It is derived into
episodes like the real corpus, so the same imports run on it, and any frame read back anywhere
(a JPEG row, a clip, a browser's canvas) can be checked exactly.
"""

import json
import subprocess
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from ..accuracy.barcode import encode
from .derive import DeriveParams, _stat_values, derive
from .transcode import DEFAULTS, encoder_args


DEFAULT_CAMERAS = (
    "observation.images.cam_high",
    "observation.images.cam_left_wrist",
    "observation.images.cam_low",
    "observation.images.cam_right_wrist",
)
#: Six episodes over 600 frames, two of them starting on an odd frame.
DEFAULT_PROBE_BOUNDARIES = [0, 100, 203, 300, 410, 517, 600]
_VECTOR = ["state"]
_STATS = ["min", "max", "mean", "std", "count", "q01", "q10", "q50", "q90", "q99"]
_DIM = 14


def _encode_video(
    path: Path, frames: int, camera: int, fps: int, width: int, height: int, codec: str = "h264"
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    command = [
        "ffmpeg",
        "-nostdin",
        "-v",
        "error",
        "-y",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "gray",
        "-s",
        f"{width}x{height}",
        "-r",
        str(fps),
        "-i",
        "-",
        *encoder_args(codec, **{k: v for k, v in DEFAULTS[codec].items() if k in ("gop", "crf", "preset")}),
        "-pix_fmt",
        "yuv420p",
        "-video_track_timescale",
        "15360",
        "-movflags",
        "+faststart",
        str(path),
    ]
    with subprocess.Popen(command, stdin=subprocess.PIPE) as process:
        assert process.stdin is not None
        for frame in range(frames):
            process.stdin.write(encode(frame, camera, width, height).tobytes())
        process.stdin.close()
        if process.wait() != 0:
            raise RuntimeError(f"ffmpeg failed to encode {path}")


def make_probe_source(
    out: Path,
    *,
    frames: int = 600,
    fps: int = 30,
    width: int = 640,
    height: int = 480,
    cameras: tuple[str, ...] = DEFAULT_CAMERAS,
    seed: int = 0,
    codec: str = "h264",
) -> Path:
    """Write a one-episode LeRobot v3 recording with barcoded frames to ``out``."""
    if len(cameras) > 4:
        raise ValueError("the barcode holds at most 4 cameras")
    cameras = tuple(sorted(cameras))
    video_path = "videos/{video_key}/chunk-{chunk_index:03d}/file-{file_index:03d}.mp4"
    data_path = "data/chunk-{chunk_index:03d}/file-{file_index:03d}.parquet"
    for ordinal, key in enumerate(cameras):
        _encode_video(
            out / video_path.format(video_key=key, chunk_index=0, file_index=0),
            frames,
            ordinal,
            fps,
            width,
            height,
            codec,
        )

    rng = np.random.default_rng(seed)
    state = rng.normal(size=(frames, _DIM)).astype(np.float32)
    action = (state + rng.normal(scale=0.01, size=(frames, _DIM))).astype(np.float32)
    vector = pa.list_(pa.float32(), _DIM)
    data = pa.table(
        {
            "observation.state": pa.FixedSizeListArray.from_arrays(pa.array(state.ravel()), _DIM),
            "action": pa.FixedSizeListArray.from_arrays(pa.array(action.ravel()), _DIM),
            "timestamp": pa.array((np.arange(frames) / fps).astype(np.float32)),
            "frame_index": pa.array(np.arange(frames, dtype=np.int64)),
            "episode_index": pa.array(np.zeros(frames, dtype=np.int64)),
            "index": pa.array(np.arange(frames, dtype=np.int64)),
            "task_index": pa.array(np.zeros(frames, dtype=np.int64)),
        },
        schema=pa.schema(
            [
                pa.field("observation.state", vector, nullable=False),
                pa.field("action", vector, nullable=False),
                pa.field("timestamp", pa.float32(), nullable=False),
                pa.field("frame_index", pa.int64(), nullable=False),
                pa.field("episode_index", pa.int64(), nullable=False),
                pa.field("index", pa.int64(), nullable=False),
                pa.field("task_index", pa.int64(), nullable=False),
            ]
        ),
    )
    data_file = out / data_path.format(chunk_index=0, file_index=0)
    data_file.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(data, data_file)

    columns: dict[str, pa.Array] = {
        "episode_index": pa.array([0], pa.int64()),
        "tasks": pa.array([["probe"]], pa.list_(pa.string())),
        "length": pa.array([frames], pa.int64()),
        "data/chunk_index": pa.array([0], pa.int64()),
        "data/file_index": pa.array([0], pa.int64()),
        "dataset_from_index": pa.array([0], pa.int64()),
        "dataset_to_index": pa.array([frames], pa.int64()),
    }
    for key in cameras:
        columns[f"videos/{key}/chunk_index"] = pa.array([0], pa.int64())
        columns[f"videos/{key}/file_index"] = pa.array([0], pa.int64())
        columns[f"videos/{key}/from_timestamp"] = pa.array([0.0], pa.float64())
        columns[f"videos/{key}/to_timestamp"] = pa.array([frames / fps], pa.float64())
    for feature in ("observation.state", "action", "timestamp", "frame_index", "episode_index", "index"):
        values = np.asarray(data.column(feature).to_pylist(), dtype=np.float64)
        for stat in _STATS:
            kind = pa.list_(pa.int64()) if stat == "count" else pa.list_(pa.float64())
            columns[f"stats/{feature}/{stat}"] = pa.array([_stat_values(values, stat)], kind)
    columns["meta/episodes/chunk_index"] = pa.array([0], pa.int64())
    columns["meta/episodes/file_index"] = pa.array([0], pa.int64())
    episodes_file = out / "meta" / "episodes" / "chunk-000" / "file-000.parquet"
    episodes_file.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.table(columns), episodes_file)
    pq.write_table(
        pa.table({"task_index": pa.array([0], pa.int64()), "task": ["probe"]}), out / "meta" / "tasks.parquet"
    )

    names = [f"joint_{i}" for i in range(_DIM)]
    features: dict[str, dict] = {
        "observation.state": {"dtype": "float32", "shape": [_DIM], "names": names},
        "action": {"dtype": "float32", "shape": [_DIM], "names": names},
    }
    for key in cameras:
        features[key] = {
            "dtype": "video",
            "shape": [height, width, 3],
            "names": ["height", "width", "channels"],
            "info": {"video.height": height, "video.width": width, "video.codec": codec, "video.fps": fps},
        }
    for key, dtype in (
        ("timestamp", "float32"),
        ("frame_index", "int64"),
        ("episode_index", "int64"),
        ("index", "int64"),
        ("task_index", "int64"),
    ):
        features[key] = {"dtype": dtype, "shape": [1], "names": None}
    info = {
        "codebase_version": "v3.0",
        "robot_type": "probe",
        "total_episodes": 1,
        "total_frames": frames,
        "total_tasks": 1,
        "chunks_size": 1000,
        "fps": fps,
        "splits": {"train": "0:1"},
        "data_path": data_path,
        "video_path": video_path,
        "features": features,
    }
    (out / "meta" / "info.json").write_text(json.dumps(info, indent=4) + "\n", encoding="utf-8")
    (out / "meta" / "stats.json").write_text("{}\n", encoding="utf-8")
    return out


def make_probe_corpus(
    root: Path,
    *,
    frames: int = 600,
    boundaries: list[int] | None = None,
    replicas: int = 1,
    width: int = 640,
    height: int = 480,
    overwrite: bool = False,
    codec: str = "h264",
) -> tuple[Path, dict]:
    """Write a probe recording under ``root/probe[-<codec>]-source``, derived into ``root/probe[-<codec>]``.

    H.264 keeps the plain names, so that the probe corpus of earlier runs keeps its revision.
    """
    stem = "probe" if codec == "h264" else f"probe-{codec}"
    source = make_probe_source(root / f"{stem}-source", frames=frames, width=width, height=height, codec=codec)
    out = root / stem
    params = DeriveParams(boundaries=boundaries or list(DEFAULT_PROBE_BOUNDARIES), replicas=replicas, name=stem)
    manifest = derive(source, out, params, verify_source=False, overwrite=overwrite)
    return out, manifest
