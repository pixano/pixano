# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Derive a versioned LeRobot v3 corpus with shared shards from a one-episode recording.

The question: how does an import behave on a real multi-camera recording whose video shards
hold several episodes each, as LeRobot v3 writes them? The lab's sample holds one episode. Cutting
it into several episodes changes only the metadata: the video shards are copied byte for byte, so
the codec, the bitrate and the GOP are those of the recorder.

What is rewritten:

- ``data/chunk-000/file-<r>.parquet``: the same rows, with ``episode_index`` set per episode,
  ``frame_index`` restarting at 0 in each episode, ``timestamp = frame_index / fps`` (episode
  relative, as LeRobot writes it), and a global ``index``;
- ``meta/episodes/chunk-000/file-000.parquet``: one row per episode, with its length, its rows
  in the data file, and per camera the window ``[start / fps, end / fps)`` inside the shard. The
  statistics of the data columns are recomputed; the image statistics are copied (flagged in the
  manifest);
- ``meta/info.json``: the totals and the split.

With ``replicas > 1`` every shard is copied again as ``file-<r>.mp4``, with its own episodes, to
scale the corpus without new content.

Boundaries that are not keyframes are wanted: a stream copy that starts there is where frame
accuracy breaks.
"""

import json
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from .manifest import MANIFEST_FORMAT, list_files, revision, sha256_file, write_manifest
from .media import keyframes, probe_stream, window_bytes
from .recorder import recorder


#: The default cut of the lab's 1879-frame sample: six episodes, two of them starting on an odd
#: frame, which is not a keyframe at GOP=2.
DEFAULT_BOUNDARIES = [0, 300, 613, 912, 1242, 1559, 1879]


@dataclass
class DeriveParams:
    """How to cut and scale a source recording."""

    boundaries: list[int] = field(default_factory=lambda: list(DEFAULT_BOUNDARIES))
    replicas: int = 1
    name: str = ""


@dataclass
class _Source:
    root: Path
    info: dict[str, Any]
    video_keys: list[str]
    episode_row: dict[str, Any]
    episodes_schema: pa.Schema
    episodes_file: Path
    data_file: Path
    shards: dict[str, Path]


def _load_source(source: Path) -> _Source:
    info = json.loads((source / "meta" / "info.json").read_text(encoding="utf-8"))
    if not str(info.get("codebase_version", "")).startswith("v3"):
        raise ValueError(f"{source}: only LeRobot v3 sources can be derived (got {info.get('codebase_version')}).")
    episodes_files = sorted((source / "meta" / "episodes").rglob("*.parquet"))
    data_files = sorted((source / "data").rglob("*.parquet"))
    if len(episodes_files) != 1 or len(data_files) != 1:
        raise ValueError(f"{source}: expected one episodes parquet and one data parquet.")
    episodes = pq.read_table(episodes_files[0])
    if episodes.num_rows != 1:
        raise ValueError(f"{source}: expected a one-episode recording, found {episodes.num_rows} episodes.")
    row = episodes.to_pylist()[0]
    video_keys = sorted(key for key, feature in info["features"].items() if feature.get("dtype") == "video")
    template = info["video_path"]
    shards = {
        key: source
        / template.format(
            video_key=key,
            chunk_index=int(row.get(f"videos/{key}/chunk_index", 0) or 0),
            file_index=int(row.get(f"videos/{key}/file_index", 0) or 0),
        )
        for key in video_keys
    }
    return _Source(source, info, video_keys, row, episodes.schema, episodes_files[0], data_files[0], shards)


def verify_recorder_manifest(source: Path) -> dict[str, Any]:
    """Check the source files against the recorder's manifests (``dorsal/manifests``), when present."""
    manifests = sorted((source / "dorsal" / "manifests").glob("*.json"))
    if not manifests:
        return {"verified": False, "reason": "no recorder manifest"}
    checked = 0
    for manifest in manifests:
        for entry in json.loads(manifest.read_text(encoding="utf-8")).get("files", []):
            path = source / entry["path"]
            if path.stat().st_size != entry["bytes"] or sha256_file(path) != entry["sha256"]:
                raise ValueError(f"{path} does not match the recorder manifest {manifest.name}.")
            checked += 1
    return {"verified": True, "files": checked, "manifests": [m.name for m in manifests]}


def _stat_values(values: np.ndarray, stat: str) -> list:
    if stat == "count":
        return [int(values.shape[0])]
    if stat in ("min", "max", "mean", "std"):
        result = getattr(np, stat)(values, axis=0)
    elif stat.startswith("q") and stat[1:].isdigit():
        result = np.quantile(values, int(stat[1:]) / 100.0, axis=0)
    else:
        raise ValueError(f"unknown statistic {stat}")
    return np.atleast_1d(result).astype(float).tolist()


def _episode_row(
    src: _Source,
    part: pa.Table,
    episode_index: int,
    replica: int,
    start: int,
    end: int,
    total: int,
    fps: float,
    copied: set[str],
) -> dict[str, Any]:
    row = dict(src.episode_row)
    row.update(
        {
            "episode_index": episode_index,
            "length": end - start,
            "data/chunk_index": 0,
            "data/file_index": replica,
            "dataset_from_index": replica * total + start,
            "dataset_to_index": replica * total + end,
        }
    )
    for key in src.video_keys:
        row[f"videos/{key}/chunk_index"] = 0
        row[f"videos/{key}/file_index"] = replica
        row[f"videos/{key}/from_timestamp"] = start / fps
        row[f"videos/{key}/to_timestamp"] = end / fps
    for column in src.episodes_schema.names:
        if not column.startswith("stats/"):
            continue
        _, feature, stat = column.split("/", 2)
        if feature in part.column_names:
            values = np.asarray(part.column(feature).to_pylist(), dtype=np.float64)
            row[column] = _stat_values(values, stat)
        else:
            copied.add(column)
    return row


def _replace(table: pa.Table, name: str, values: np.ndarray) -> pa.Table:
    index = table.schema.get_field_index(name)
    if index < 0:
        return table
    column_field = table.schema.field(index)
    return table.set_column(index, column_field, pa.array(values, type=column_field.type))


def derive(source: Path, out: Path, params: DeriveParams, *, verify_source: bool = True, overwrite: bool = False):
    """Write a derived corpus to ``out`` and return its manifest."""
    src = _load_source(source)
    verification = verify_recorder_manifest(source) if verify_source else {"verified": False, "reason": "skipped"}
    fps = float(src.info["fps"])
    data = pq.read_table(src.data_file)
    data = data.sort_by("index") if "index" in data.column_names else data
    total = data.num_rows
    bounds = params.boundaries
    if bounds[0] != 0 or bounds[-1] != total or any(left >= right for left, right in zip(bounds, bounds[1:])):
        raise ValueError(f"boundaries must rise strictly from 0 to {total}: {bounds}")
    if params.replicas < 1:
        raise ValueError("replicas must be at least 1")

    if out.exists():
        if not overwrite:
            raise FileExistsError(f"{out} exists; pass overwrite to replace it.")
        shutil.rmtree(out)
    (out / "meta" / "episodes" / "chunk-000").mkdir(parents=True)

    windows = list(zip(bounds, bounds[1:]))
    per_replica = len(windows)
    episode_rows: list[dict[str, Any]] = []
    episodes_meta: list[dict[str, Any]] = []
    copied: set[str] = set()
    first_shard = src.shards[src.video_keys[0]]
    key_frames = set(keyframes(first_shard))
    for replica in range(params.replicas):
        for key in src.video_keys:
            target = out / src.info["video_path"].format(video_key=key, chunk_index=0, file_index=replica)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src.shards[key], target)
        parts = []
        for ordinal, (start, end) in enumerate(windows):
            episode_index = replica * per_replica + ordinal
            length = end - start
            part = data.slice(start, length)
            part = _replace(part, "episode_index", np.full(length, episode_index, dtype=np.int64))
            part = _replace(part, "frame_index", np.arange(length, dtype=np.int64))
            part = _replace(part, "timestamp", (np.arange(length) / fps).astype(np.float32))
            part = _replace(part, "index", np.arange(start, end, dtype=np.int64) + replica * total)
            parts.append(part)
            episode_rows.append(_episode_row(src, part, episode_index, replica, start, end, total, fps, copied))
            episodes_meta.append(
                {
                    "episode_index": episode_index,
                    "replica": replica,
                    "start": start,
                    "end": end,
                    "length": length,
                    "starts_on_keyframe": start in key_frames,
                    "window_bytes": {key: window_bytes(src.shards[key], start, end) for key in src.video_keys},
                }
            )
        data_target = out / src.info["data_path"].format(chunk_index=0, file_index=replica)
        data_target.parent.mkdir(parents=True, exist_ok=True)
        pq.write_table(pa.concat_tables(parts), data_target)

    pq.write_table(
        pa.Table.from_pylist(episode_rows, schema=src.episodes_schema),
        out / "meta" / "episodes" / "chunk-000" / "file-000.parquet",
    )
    info = dict(src.info)
    info["total_episodes"] = len(episode_rows)
    info["total_frames"] = total * params.replicas
    info["splits"] = {"train": f"0:{len(episode_rows)}"}
    (out / "meta" / "info.json").write_text(json.dumps(info, indent=4) + "\n", encoding="utf-8")
    for name in ("tasks.parquet", "stats.json"):
        if (source / "meta" / name).is_file():
            shutil.copyfile(source / "meta" / name, out / "meta" / name)

    files = list_files(out)
    rev = revision(files)
    stem = params.name or source.name
    manifest = {
        "format": MANIFEST_FORMAT,
        "name": f"{stem}-v3-{per_replica}x{params.replicas}@{rev}",
        "revision": rev,
        "params": {"boundaries": bounds, "replicas": params.replicas},
        "fps": fps,
        "video_keys": src.video_keys,
        "frames_per_replica": total,
        "episodes": episodes_meta,
        "codecs": {key: _codec_summary(src.shards[key]) for key in src.video_keys},
        "copied_statistics": sorted(copied),
        "source": {
            "name": source.name,
            "revision": revision(
                [
                    {"path": str(p.relative_to(source)), "bytes": p.stat().st_size, "sha256": sha256_file(p)}
                    for p in sorted({src.data_file, src.episodes_file, *src.shards.values()})
                ]
            ),
            "recorder_manifest": verification,
        },
        "recorder": recorder(source),
        "transcode": _transcode_record(source),
        "files": files,
    }
    write_manifest(out, manifest)
    return manifest


def _transcode_record(source: Path) -> dict[str, Any] | None:
    from .transcode import TRANSCODE_NAME

    path = source / TRANSCODE_NAME
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def _codec_summary(shard: Path) -> dict[str, Any]:
    stream = probe_stream(shard)
    keys = keyframes(shard)
    intervals = np.diff(keys) if len(keys) > 1 else np.array([0])
    return {
        "codec": stream.get("codec_name"),
        "profile": stream.get("profile"),
        "level": stream.get("level"),
        "pix_fmt": stream.get("pix_fmt"),
        "width": stream.get("width"),
        "height": stream.get("height"),
        "r_frame_rate": stream.get("r_frame_rate"),
        "has_b_frames": stream.get("has_b_frames"),
        "bit_rate": stream.get("bit_rate"),
        "keyframes": len(keys),
        "gop_max": int(intervals.max()),
        "gop_median": float(np.median(intervals)),
    }


def validate(root: Path, manifest: dict[str, Any]) -> dict[str, Any]:
    """Check a derived corpus with the product's own parser and analyzer."""
    from pixano.datasets.io.api import analyze
    from pixano.datasets.io.formats.lerobot.layout import parse_layout
    from pixano.datasets.io.spec import ImportSpec

    layout = parse_layout(root)
    expected = {item["episode_index"]: item for item in manifest["episodes"]}
    if len(layout.episodes) != len(expected):
        raise ValueError(f"parse_layout found {len(layout.episodes)} episodes, the manifest {len(expected)}.")
    fps = float(manifest["fps"])
    for episode in layout.episodes:
        item = expected[episode.index]
        for camera in episode.cameras.values():
            if round(camera.from_timestamp * fps) != item["start"] or round(camera.to_timestamp * fps) != item["end"]:
                raise ValueError(f"episode {episode.index}: window does not match the manifest.")
    plan = analyze(root, ImportSpec(format="lerobot"))
    if not plan.report.is_valid:
        raise ValueError(f"the product's analyze rejects the corpus: {plan.report}")
    return {"episodes": len(layout.episodes), "records": plan.totals.records}
